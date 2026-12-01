import threading
import time
from collections.abc import Callable, Collection, Hashable, Mapping, Set
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

from modal._utils.async_utils import synchronizer
from modal.client import _Client
from modal_proto import api_pb2

from berd.backends.chunk_calls import ChunkCall

LOOK_SECONDS = 0.5
LATER_LOOK_SECONDS = 2.0
LIST_IS_BEHIND_SECONDS = 8.0
STOPS_SECONDS = 30.0
ASK_AGAIN_SECONDS = 20.0
ASKS_AGAIN = 6
CALLS_LISTED = 20
CALLS_LISTED_FOR_A_WORKER = 4
GONE_LOOK_SECONDS = 2.0
A_CONTAINER_MAY_RUN_IT = (
    "FUNCTION_CALL_INPUT_STATUS_RUNNING",
    "FUNCTION_CALL_INPUT_STATUS_PENDING",
)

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


@synchronizer.create_blocking
async def calls_no_container_runs(
    function_id: str, listed: int, calls: Collection[str]
) -> set[str]:
    """Of these calls of a function, those Modal says no container runs now.

    Modal ends a worker container now and then: it preempts it. It runs the
    call that container had again by itself, when a container is free, and
    tells nobody. Two things of Modal's own say that the container is gone:

    - Its list of the calls of a function has a status for each call and the
      container that took it last. For a call whose container is gone it goes
      on saying "running", with that container, for about 14 seconds. Then it
      says "failure", still with that container, until the call starts again:
      then "running", with the new one.
    - The record of a container has when it finished, 2 seconds after it was
      ended.

    So no container runs a call when the list says anything but "running" or
    "pending" of it, or when the record of the container it names has a
    finish time. A call the list says "pending" of with no container is one
    the list is behind with, and counts as running.

    Measured on 1 December 2026 with Modal's client 1.6.4, by stopping a
    container while its call ran: Modal answers that as it answers a
    preemption. Both are requests of the client and not calls Modal
    documents, so whoever asks takes any failure of this as no answer.
    """
    client = await _Client.from_env()
    answer = await client._stub.FunctionCallFetch(
        api_pb2.FunctionCallFetchRequest(
            function_id=function_id,
            tail=api_pb2.FunctionCallFetchRequest.Tail(count=listed),
        )
    )
    may_run = {
        api_pb2.FunctionCallInputStatus.Value(name) for name in A_CONTAINER_MAY_RUN_IT
    }
    none_runs: set[str] = set()
    named: dict[str, str] = {}
    for of_a_call in answer.function_call_inputs:
        call = of_a_call.function_call_id
        if call not in calls:
            continue
        if of_a_call.status not in may_run:
            none_runs.add(call)
        elif of_a_call.container_id:
            named[call] = of_a_call.container_id
    for call, container in named.items():
        record = await client._stub.TaskGetInfo(
            api_pb2.TaskGetInfoRequest(task_id=container)
        )
        if record.info.finished_at:
            none_runs.add(call)
    return none_runs


def calls_to_list(workers: int) -> int:
    return max(CALLS_LISTED, CALLS_LISTED_FOR_A_WORKER * workers)


def at_once(work: Callable[[], object]) -> None:
    work()


class Beside:
    """Does pieces of work one after the other, beside the thread that asks.

    The job process asks Modal for the containers of its workers and stops
    them here, so that neither its rounds nor the video wait for a request.
    """

    def __init__(self) -> None:
        self.thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stops")
        self.asked: list[Future[None]] = []

    def __call__(self, work: Callable[[], object]) -> None:
        self.asked.append(self.thread.submit(at_once, work))

    def wait(self, seconds: float = STOPS_SECONDS) -> None:
        wait(self.asked, timeout=seconds)
        self.thread.shutdown(wait=False, cancel_futures=True)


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


@dataclass(frozen=True)
class TakenLate:
    """The containers that came for a call after it was ended, and for no chunk of the job.

    `left` says that they were not stopped: a chunk's call waits for their card.
    """

    containers: frozenset[str]
    left: bool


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
    beside: Callable[[Callable[[], object]], object] = at_once
    out: set[str] = field(default_factory=set, init=False)
    done: set[str] = field(default_factory=set, init=False)
    stopped: set[str] = field(default_factory=set, init=False)
    looked: float | None = field(default=None, init=False)
    looking: bool = field(default=False, init=False)
    to_look_for: bool = field(default=True, init=False)
    changed: float | None = field(default=None, init=False)
    not_listed: str | None = field(default=None, init=False)
    not_stopped: set[str] = field(default_factory=set, init=False)
    taken: set[str] = field(default_factory=set, init=False)
    not_named: set[str] = field(default_factory=set, init=False)
    unnamed_since: dict[str, float] = field(default_factory=dict, init=False)
    asked_again: dict[str, int] = field(default_factory=dict, init=False)
    asking_again: bool = field(default=False, init=False)
    late: dict[str, TakenLate] = field(default_factory=dict, init=False)
    card_of: dict[str, Hashable] = field(default_factory=dict, init=False)
    of_workers: set[str] = field(default_factory=set, init=False)
    has_a_container: set[str] = field(default_factory=set, init=False)
    lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    one_at_a_time: threading.Lock = field(default_factory=threading.Lock, init=False)

    @property
    def leaves_some(self) -> bool:
        """Whether Modal gave no list once or refused a stop, so that containers stay."""
        return self.not_listed is not None or bool(self.not_stopped)

    def watched(
        self, call_id: str, call: ChunkCall, card: Hashable = None
    ) -> ChunkCall:
        """Takes a call that went out for a chunk, and the card it asks for a worker with."""
        with self.lock:
            self.out.add(call_id)
            self.card_of[call_id] = card
        return TellsItsEnd(call, lambda: self.ended(call_id))

    def ended(self, call_id: str) -> None:
        with self.lock:
            self.done.add(call_id)
            self.to_look_for = True
            self.changed = self.clock()

    def withdrawn(self, call_id: str) -> None:
        """A call that was cancelled before a container took it is no chunk that is out.

        It stays a call of this job: a container can take it after the cancel,
        and is then looked for.
        """
        with self.lock:
            if call_id not in self.out:
                return
            self.out.discard(call_id)
            self.done.discard(call_id)
            self.taken.add(call_id)
            self.unnamed_since[call_id] = self.clock()

    def taken_back(self, call_ids: Collection[str]) -> None:
        """Stops the containers of calls that were cancelled while their chunks rendered.

        Such a call is no chunk that is out, and its container holds nothing:
        Modal would keep it for up to half a minute. Modal is asked once which
        container held each call. A call it names none for stops nothing and
        is told by `calls_not_named`.
        """
        calls = self.out_no_longer(call_ids)
        if calls:
            self.beside(lambda: self.stop_those_of(calls))

    def out_no_longer(self, call_ids: Collection[str]) -> set[str]:
        """Takes these calls from the chunks that are out, and gives those that were among them."""
        with self.lock:
            calls = self.out & set(call_ids)
            self.out -= calls
            self.done -= calls
            self.taken |= calls
        return calls

    def stop_those_of(self, calls: Set[str]) -> None:
        containers = self.listed_for_this_job()
        if containers is None:
            return
        with self.lock:
            rendering = self.out - self.done
            self.not_named |= calls - containers.keys()
            for call in calls - containers.keys():
                self.unnamed_since[call] = self.clock()
        self.stop_all_but(
            {call: containers[call] for call in calls & containers.keys()},
            {c for call in rendering & containers.keys() for c in containers[call]},
        )

    def stop_those_ended(
        self, call_ids: Collection[str], seconds: float = STOPS_SECONDS
    ) -> None:
        """Stops the containers of calls that were ended, and waits until they are stopped.

        For the calls that were ended while another call of their chunk went
        on: a worker of such a call can still render when every chunk is done,
        and the video is made next. Modal is asked once which containers hold
        these calls, and they are stopped before this returns. It waits for
        nothing else that was asked `beside`, and `seconds` at the most.
        """
        self.out_no_longer(call_ids)
        last = ThreadPoolExecutor(max_workers=1, thread_name_prefix="last-stops")
        wait([last.submit(self.stop_those_of, set(call_ids))], timeout=seconds)
        last.shutdown(wait=False)

    def calls_not_named(self) -> Set[str]:
        """The calls that were taken back and that Modal named no container for, told once."""
        with self.lock:
            not_named, self.not_named = self.not_named, set()
        return not_named

    def taken_late(self) -> Mapping[str, TakenLate]:
        """The cancelled calls that Modal named a container for when it was asked again, told once.

        With each, the containers among them that are no workers of the job.
        """
        with self.lock:
            late, self.late = self.late, {}
        return late

    def look_for_those_taken_late(self) -> None:
        """Asks Modal again which container holds a cancelled call it named none for.

        A container can take a call after the call was cancelled: Modal was
        seen to give four such calls to containers 11 to 14 seconds later. It
        renders nothing of the job, and Modal bills it until it is gone. Modal
        is asked `ASK_AGAIN_SECONDS` after the cancel, and then after twice as
        long each time, `ASKS_AGAIN` times in all.

        A container it names then is one of two. A worker of the job, which
        took the call between two chunks: Modal has listed it for a call that
        was out for a chunk or gave its result. It is left alone, and it is
        counted as the worker it is. Or a container that came for cancelled
        calls alone: it is told by `taken_late`, and it is stopped, unless a
        call that is out for a chunk waits for a container with its card. That
        call is what it takes next.
        """
        with self.lock:
            now = self.clock()
            due = {
                call
                for call, since in self.unnamed_since.items()
                if now - since >= ASK_AGAIN_SECONDS * 2 ** self.asked_again.get(call, 0)
            }
            if not due or self.asking_again:
                return
            self.asking_again = True
            for call in due:
                self.asked_again[call] = self.asked_again.get(call, 0) + 1
                if self.asked_again[call] >= ASKS_AGAIN:
                    del self.unnamed_since[call]
        self.beside(lambda: self.stop_those_taken_late(due))

    def stop_those_taken_late(self, asked_for: Set[str]) -> None:
        try:
            containers = self.listed_for_this_job()
            if containers is None:
                return
            found = asked_for & containers.keys()
            with self.lock:
                waiting = self.out - self.done - self.has_a_container
                waited_for = {self.card_of.get(call) for call in waiting}
                for call in found:
                    self.unnamed_since.pop(call, None)
                    self.late[call] = TakenLate(
                        frozenset(containers[call] - self.of_workers),
                        self.card_of.get(call) in waited_for,
                    )
                to_stop = {
                    call: self.late[call].containers
                    for call in found
                    if not self.late[call].left
                }
            self.stop_all_but(to_stop, set())
        finally:
            with self.lock:
                self.asking_again = False

    def look(self) -> None:
        """Looks for free containers when one may have become free, and no more.

        Modal's list names the container of a call 1 to 6 seconds after the
        container began it. Until it has named one for every call that renders,
        the job process cannot tell which containers are free, so it asks twice
        a second for some seconds and less often after that. Once it can tell,
        it asks again only when a call has ended.
        """
        with self.lock:
            if len(self.out) < self.chunks or self.looking or not self.to_look_for:
                return
            now = self.clock()
            if self.changed is None:
                self.changed = now
            behind_for_long = now - self.changed >= LIST_IS_BEHIND_SECONDS
            every = LATER_LOOK_SECONDS if behind_for_long else LOOK_SECONDS
            if self.looked is not None and now - self.looked < every:
                return
            self.looked = now
            self.looking = True
            self.to_look_for = False
            rendering = self.out - self.done
        self.beside(lambda: self.stop_the_free(rendering))

    def stop_the_free(self, rendering: Set[str]) -> None:
        try:
            containers = self.listed_for_this_job()
            if containers is None:
                return
            if rendering - containers.keys():
                with self.lock:
                    self.to_look_for = True
                return
            self.stop_all_but(
                containers, {c for call in rendering for c in containers[call]}
            )
        finally:
            with self.lock:
                self.looking = False

    def stop_all(self) -> None:
        self.beside(lambda: self.stop_all_but(self.listed_for_this_job() or {}, set()))

    def listed_for_this_job(self) -> dict[str, Set[str]] | None:
        try:
            listed = self.listed_by_modal()
        except Exception as error:
            if self.not_listed != str(error):
                self.not_listed = str(error)
                self.tell(f"Modal did not list the containers of the workers: {error}")
            return None
        with self.lock:
            for call in self.out & listed.keys():
                self.has_a_container.add(call)
                self.of_workers |= listed[call]
            ours = self.out | self.taken
            return {call: listed[call] for call in ours & listed.keys()}

    def stop_all_but(self, containers: Containers, busy: Set[str]) -> None:
        """Stops the containers that are not busy, and returns when they are stopped.

        One thread at a time, so that a container another thread is stopping
        is stopped when this returns.
        """
        with self.one_at_a_time:
            listed = {c for held in containers.values() for c in held}
            free = listed - busy - self.stopped
            if not free:
                return
            self.stopped |= free
            with ThreadPoolExecutor(max_workers=len(free)) as all_together:
                for told in all_together.map(self.stopped_or_not, sorted(free)):
                    self.tell(told)

    def stopped_or_not(self, container: str) -> str:
        try:
            self.stop(container)
        except Exception as error:
            with self.lock:
                self.not_stopped.add(container)
            return f"the worker container {container} was not stopped: {error}"
        return f"the worker container {container} has no chunk left and is stopped"
