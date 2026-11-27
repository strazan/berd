import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from modal._utils.async_utils import synchronizer
from modal.client import _Client
from modal_proto import api_pb2

from blendercloud.backends.chunk_calls import ChunkCall
from blendercloud.core.job import Chunk

CONTAINER_VARIABLE = "MODAL_TASK_ID"
LOOK_SECONDS = 2.0


def this_container() -> str:
    return os.environ.get(CONTAINER_VARIABLE, "")


@synchronizer.create_blocking
async def stop_container(container: str) -> None:
    client = await _Client.from_env()
    await client._stub.ContainerStop(
        api_pb2.ContainerStopRequest(task_id=container, graceful=False)
    )


@dataclass
class TellsItsEnd:
    call: ChunkCall
    ended: Callable[[], object]

    def get(self, timeout: float) -> object:
        result = self.call.get(timeout=timeout)
        self.ended()
        return result

    def cancel(self) -> object:
        return self.call.cancel()


@dataclass
class WorkersOfAJob:
    """Stops the worker containers of a job that no chunk is left for.

    Modal keeps a container some ten to thirty seconds after its last call and
    bills them. Only the job process knows that no call will come: when every
    chunk is out and a worker has started on each, a container that holds no
    chunk that still renders has nothing left to do.
    """

    chunks: Sequence[Chunk]
    container_of: Callable[[Chunk], str | None]
    stop: Callable[[str], object]
    tell: Callable[[str], object] = lambda line: None
    clock: Callable[[], float] = time.monotonic
    out: set[Chunk] = field(default_factory=set, init=False)
    done: set[Chunk] = field(default_factory=set, init=False)
    held_by: dict[Chunk, str] = field(default_factory=dict, init=False)
    stopped: set[str] = field(default_factory=set, init=False)
    looked: float | None = field(default=None, init=False)

    def watched(self, chunk: Chunk, call: ChunkCall) -> ChunkCall:
        self.out.add(chunk)
        return TellsItsEnd(call, lambda: self.done.add(chunk))

    def look(self) -> None:
        if len(self.out) < len(self.chunks):
            return
        now = self.clock()
        if self.looked is not None and now - self.looked < LOOK_SECONDS:
            return
        self.looked = now
        rendering = self.out - self.done
        self.learn(self.out - self.held_by.keys() | rendering)
        if rendering - self.held_by.keys():
            return
        self.stop_all_but({self.held_by[chunk] for chunk in rendering})

    def stop_all(self) -> None:
        try:
            self.learn(self.out)
        except Exception as error:
            self.tell(f"the containers of the job could not be read: {error}")
        self.stop_all_but(set())

    def learn(self, chunks: set[Chunk]) -> None:
        for chunk in chunks:
            container = self.container_of(chunk)
            if container:
                self.held_by[chunk] = container

    def stop_all_but(self, busy: set[str]) -> None:
        for container in sorted(set(self.held_by.values()) - busy - self.stopped):
            self.stopped.add(container)
            try:
                self.stop(container)
            except Exception as error:
                self.tell(f"the worker container {container} was not stopped: {error}")
            else:
                self.tell(
                    f"the worker container {container} has no chunk left and is stopped"
                )
