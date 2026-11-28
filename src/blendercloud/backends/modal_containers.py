import time
from collections.abc import Callable, Mapping, Set
from dataclasses import dataclass, field

from modal._utils.async_utils import synchronizer
from modal.client import _Client
from modal_proto import api_pb2

from blendercloud.backends.chunk_calls import ChunkCall

LOOK_SECONDS = 2.0
CALLS_LISTED = 20
CALLS_LISTED_FOR_A_WORKER = 4

Containers = Mapping[str, Set[str]]


@synchronizer.create_blocking
async def stop_container(container: str) -> None:
    client = await _Client.from_env()
    await client._stub.ContainerStop(
        api_pb2.ContainerStopRequest(task_id=container, graceful=False)
    )


@synchronizer.create_blocking
async def containers_of_calls(function_id: str, calls: int) -> dict[str, set[str]]:
    """What Modal lists for the last calls of a function: the containers of each."""
    client = await _Client.from_env()
    answer = await client._stub.FunctionCallFetch(
        api_pb2.FunctionCallFetchRequest(
            function_id=function_id,
            tail=api_pb2.FunctionCallFetchRequest.Tail(count=calls),
        )
    )
    containers: dict[str, set[str]] = {}
    for listed in answer.function_call_inputs:
        if listed.container_id:
            containers.setdefault(listed.function_call_id, set()).add(
                listed.container_id
            )
    return containers


def calls_to_list(workers: int) -> int:
    return max(CALLS_LISTED, CALLS_LISTED_FOR_A_WORKER * workers)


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
    chunk is out and a container has taken each, a container that holds no
    chunk that still renders has nothing left to do.

    Which container holds a call is taken from Modal alone, for the calls this
    job process made. Nothing a worker wrote is read for it: a worker runs a
    scene that may be hostile, and what it writes could name the container of
    another job.
    """

    chunks: int
    listed_by_modal: Callable[[], Containers]
    stop: Callable[[str], object]
    tell: Callable[[str], object] = lambda line: None
    clock: Callable[[], float] = time.monotonic
    out: set[str] = field(default_factory=set, init=False)
    done: set[str] = field(default_factory=set, init=False)
    stopped: set[str] = field(default_factory=set, init=False)
    looked: float | None = field(default=None, init=False)
    not_listed: str | None = field(default=None, init=False)
    not_stopped: set[str] = field(default_factory=set, init=False)

    @property
    def leaves_some(self) -> bool:
        """Whether Modal gave no list once or refused a stop, so that containers stay."""
        return self.not_listed is not None or bool(self.not_stopped)

    def watched(self, call_id: str, call: ChunkCall) -> ChunkCall:
        self.out.add(call_id)
        return TellsItsEnd(call, lambda: self.done.add(call_id))

    def look(self) -> None:
        if len(self.out) < self.chunks:
            return
        now = self.clock()
        if self.looked is not None and now - self.looked < LOOK_SECONDS:
            return
        self.looked = now
        containers = self.of_this_job()
        rendering = self.out - self.done
        if rendering - containers.keys():
            return
        self.stop_all_but(
            containers, {c for call in rendering for c in containers[call]}
        )

    def stop_all(self) -> None:
        self.stop_all_but(self.of_this_job(), set())

    def of_this_job(self) -> dict[str, Set[str]]:
        try:
            listed = self.listed_by_modal()
        except Exception as error:
            if self.not_listed != str(error):
                self.not_listed = str(error)
                self.tell(f"Modal did not list the containers of the workers: {error}")
            return {}
        return {call: listed[call] for call in self.out & listed.keys()}

    def stop_all_but(self, containers: Containers, busy: Set[str]) -> None:
        free = {c for held in containers.values() for c in held} - busy - self.stopped
        for container in sorted(free):
            self.stopped.add(container)
            try:
                self.stop(container)
            except Exception as error:
                self.not_stopped.add(container)
                self.tell(f"the worker container {container} was not stopped: {error}")
            else:
                self.tell(
                    f"the worker container {container} has no chunk left and is stopped"
                )
