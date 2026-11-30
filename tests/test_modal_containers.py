import threading
import time
from collections.abc import Callable

import pytest
from modal_proto import api_pb2

from berd.backends import modal_containers
from berd.backends.chunk_calls import ChunkCall
from berd.backends.modal_containers import (
    ASK_AGAIN_SECONDS,
    ASKS_AGAIN,
    LATER_LOOK_SECONDS,
    LIST_IS_BEHIND_SECONDS,
    LOOK_SECONDS,
    Beside,
    TakenLate,
    WorkersOfAJob,
    calls_to_list,
    containers_of_calls,
    stop_container,
)

FIRST, SECOND, THIRD = "fc-1", "fc-2", "fc-3"


class CallStandIn:
    def __init__(self) -> None:
        self.result: object = None
        self.cancelled = False

    def get(self, timeout: float) -> object:
        if self.result is None:
            raise TimeoutError
        return self.result

    def cancel(self) -> None:
        self.cancelled = True


class Job:
    def __init__(self, chunks: int) -> None:
        self.listed_by_modal: dict[str, set[str]] = {}
        self.stopped: list[str] = []
        self.told: list[str] = []
        self.now = 0.0
        self.workers = WorkersOfAJob(
            chunks,
            lambda: dict(self.listed_by_modal),
            self.stopped.append,
            self.told.append,
            lambda: self.now,
        )
        self.calls: dict[str, CallStandIn] = {}
        self.watched_calls: dict[str, ChunkCall] = {}

    def goes_out(
        self, call: str, to: str | None = None, card: str | None = None
    ) -> None:
        self.calls[call] = CallStandIn()
        self.watched_calls[call] = self.workers.watched(call, self.calls[call], card)
        if to:
            self.listed_by_modal[call] = {to}

    def ends(self, call: str) -> None:
        self.calls[call].result = ["rendered"]
        self.watched_calls[call].get(timeout=0)

    def look_later(self) -> None:
        self.now += LOOK_SECONDS
        self.workers.look()


def came_alone(*containers: str, left: bool = False) -> TakenLate:
    return TakenLate(frozenset(containers), left)


NO_CONTAINER_CAME_ALONE = came_alone()


def test_no_container_is_stopped_while_a_chunk_has_not_gone_out() -> None:
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)

    job.look_later()

    assert job.stopped == []


def test_no_container_is_stopped_while_modal_lists_none_for_a_call_that_is_out() -> (
    None
):
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.ends(FIRST)

    job.look_later()

    assert job.stopped == []


def test_container_that_holds_no_call_that_renders_is_stopped() -> None:
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)
    job.goes_out(THIRD, to="ta-3")

    job.look_later()

    assert job.stopped == ["ta-1"]
    assert job.told == ["the worker container ta-1 has no chunk left and is stopped"]


def test_container_that_took_a_later_call_too_is_not_stopped() -> None:
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)
    job.goes_out(THIRD, to="ta-1")

    job.look_later()

    assert job.stopped == []


def test_container_is_stopped_when_its_last_call_has_ended_and_only_once() -> None:
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.look_later()
    assert job.stopped == []

    job.ends(SECOND)
    job.look_later()
    job.look_later()
    job.ends(FIRST)
    job.look_later()

    assert job.stopped == ["ta-2", "ta-1"]


def test_no_container_that_modal_lists_for_a_call_that_renders_is_stopped() -> None:
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)
    job.listed_by_modal[SECOND] = {"ta-2", "ta-1"}

    job.look_later()

    assert job.stopped == []


def test_container_of_a_call_this_job_did_not_make_is_never_stopped() -> None:
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.listed_by_modal["fc-of-another-job"] = {"ta-of-another-job"}
    job.ends(FIRST)
    job.ends(SECOND)

    job.look_later()
    job.workers.stop_all()

    assert job.stopped == ["ta-1", "ta-2"]


def test_container_of_a_call_that_was_taken_back_is_stopped_while_chunks_wait() -> None:
    job = Job(chunks=4)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.goes_out(THIRD, to="ta-3")

    job.workers.taken_back([SECOND, THIRD])

    assert job.stopped == ["ta-2", "ta-3"]
    assert job.told == [
        "the worker container ta-2 has no chunk left and is stopped",
        "the worker container ta-3 has no chunk left and is stopped",
    ]
    assert job.workers.calls_not_named() == set()
    assert not job.workers.leaves_some


def test_free_container_of_another_call_is_not_stopped_with_those_taken_back() -> None:
    job = Job(chunks=4)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.goes_out(THIRD, to="ta-3")
    job.ends(FIRST)

    job.workers.taken_back([THIRD])

    assert job.stopped == ["ta-3"]


def test_call_that_was_taken_back_is_no_chunk_that_is_out() -> None:
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.workers.taken_back([SECOND])
    job.ends(FIRST)

    job.look_later()
    assert job.stopped == ["ta-2"]

    job.goes_out(THIRD, to="ta-3")
    job.look_later()

    assert job.stopped == ["ta-2", "ta-1"]


def test_container_that_took_a_call_that_renders_is_not_stopped_for_the_one_taken_back() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-1")

    job.workers.taken_back([FIRST])

    assert job.stopped == []
    assert job.workers.calls_not_named() == set()


def test_call_that_was_taken_back_and_that_modal_names_no_container_for_is_told_once() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.goes_out(THIRD)

    job.workers.taken_back([FIRST, SECOND, THIRD])

    assert job.stopped == ["ta-1"]
    assert job.workers.calls_not_named() == {SECOND, THIRD}
    assert job.workers.calls_not_named() == set()
    assert not job.workers.leaves_some


def test_container_modal_names_later_for_a_call_that_was_taken_back_is_stopped_at_the_end() -> (
    None
):
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.workers.taken_back([SECOND])
    job.listed_by_modal[SECOND] = {"ta-2"}

    job.workers.stop_all()
    job.workers.stop_all()

    assert job.stopped == ["ta-1", "ta-2"]


def test_container_that_was_stopped_for_a_call_taken_back_is_not_stopped_again() -> (
    None
):
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.workers.taken_back([SECOND])

    job.workers.stop_all()

    assert job.stopped == ["ta-2", "ta-1"]


def test_call_this_job_did_not_make_is_not_taken_back() -> None:
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.listed_by_modal["fc-of-another-job"] = {"ta-of-another-job"}

    job.workers.taken_back(["fc-of-another-job"])
    job.workers.stop_all()

    assert job.stopped == ["ta-1"]
    assert job.workers.calls_not_named() == set()


def test_list_that_modal_does_not_give_for_a_call_taken_back_stops_nothing_and_is_told() -> (
    None
):
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")

    def no_list() -> dict[str, set[str]]:
        raise RuntimeError("Received :status = '401'")

    job.workers.listed_by_modal = no_list

    job.workers.taken_back([SECOND])

    assert job.stopped == []
    assert job.told == [
        "Modal did not list the containers of the workers: Received :status = '401'"
    ]
    assert job.workers.leaves_some


def test_stop_that_modal_refuses_for_a_call_taken_back_is_told() -> None:
    job = Job(chunks=2)

    def stop(container: str) -> None:
        raise RuntimeError("Container not found")

    job.workers.stop = stop
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")

    job.workers.taken_back([SECOND])

    assert job.told == [
        "the worker container ta-2 was not stopped: Container not found"
    ]
    assert job.workers.leaves_some


def test_containers_are_looked_for_no_more_often_than_every_two_seconds() -> None:
    job = Job(chunks=1)
    job.goes_out(FIRST, to="ta-1")
    job.workers.look()
    job.ends(FIRST)

    job.now += LOOK_SECONDS / 2
    job.workers.look()
    assert job.stopped == []

    job.now += LOOK_SECONDS / 2
    job.workers.look()
    assert job.stopped == ["ta-1"]


def test_every_container_modal_lists_for_the_calls_of_the_job_is_stopped_at_the_end() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)

    job.workers.stop_all()
    job.workers.stop_all()

    assert job.stopped == ["ta-1", "ta-2"]


def test_call_that_modal_lists_no_container_for_stops_nothing() -> None:
    job = Job(chunks=1)
    job.goes_out(FIRST)
    job.ends(FIRST)

    job.look_later()
    job.workers.stop_all()

    assert job.stopped == []


def test_stop_that_modal_refuses_is_told_and_the_other_containers_are_stopped() -> None:
    job = Job(chunks=2)
    stopped = []

    def stop(container: str) -> None:
        if container == "ta-1":
            raise RuntimeError("Container not found")
        stopped.append(container)

    job.workers.stop = stop
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")

    job.workers.stop_all()

    assert stopped == ["ta-2"]
    assert job.told == [
        "the worker container ta-1 was not stopped: Container not found",
        "the worker container ta-2 has no chunk left and is stopped",
    ]
    assert job.workers.leaves_some


def test_job_whose_containers_modal_lists_and_stops_leaves_none() -> None:
    job = Job(chunks=1)
    job.goes_out(FIRST, to="ta-1")

    job.look_later()
    job.workers.stop_all()

    assert job.stopped == ["ta-1"]
    assert not job.workers.leaves_some


def test_list_that_modal_does_not_give_stops_nothing_and_is_told_once() -> None:
    job = Job(chunks=1)
    job.goes_out(FIRST, to="ta-1")

    def no_list() -> dict[str, set[str]]:
        raise RuntimeError("Received :status = '401'")

    job.workers.listed_by_modal = no_list

    job.look_later()
    job.look_later()
    job.workers.stop_all()

    assert job.stopped == []
    assert job.told == [
        "Modal did not list the containers of the workers: Received :status = '401'"
    ]
    assert job.workers.leaves_some


def test_watched_call_gives_the_result_and_the_cancel_of_its_call() -> None:
    job = Job(chunks=1)
    job.goes_out(FIRST, to="ta-1")
    watched = job.watched_calls[FIRST]

    with pytest.raises(TimeoutError):
        watched.get(timeout=0)
    assert job.workers.done == set()

    job.calls[FIRST].result = [1]
    assert watched.get(timeout=0) == [1]
    assert job.workers.done == {FIRST}

    watched.cancel()
    assert job.calls[FIRST].cancelled


def test_more_calls_are_listed_for_a_job_of_more_workers() -> None:
    assert calls_to_list(1) == calls_to_list(4) == 20
    assert calls_to_list(10) == 40
    assert calls_to_list(50) == 200


class ModalStandIn:
    def __init__(self) -> None:
        self.asked: list[object] = []
        self.calls: list[api_pb2.FunctionCallInputInfo] = []

    async def ContainerStop(self, request: api_pb2.ContainerStopRequest) -> None:
        self.asked.append(request)

    async def FunctionCallFetch(
        self, request: api_pb2.FunctionCallFetchRequest
    ) -> api_pb2.FunctionCallFetchResponse:
        self.asked.append(request)
        return api_pb2.FunctionCallFetchResponse(function_call_inputs=self.calls)


@pytest.fixture
def modal_itself(monkeypatch: pytest.MonkeyPatch) -> ModalStandIn:
    stand_in = ModalStandIn()

    class Client:
        _stub = stand_in

    async def from_env() -> Client:
        return Client()

    monkeypatch.setattr(modal_containers._Client, "from_env", from_env)
    return stand_in


def test_container_is_stopped_at_once_through_the_request_modals_own_command_makes(
    modal_itself: ModalStandIn,
) -> None:
    stop_container("ta-1")

    assert modal_itself.asked == [
        api_pb2.ContainerStopRequest(task_id="ta-1", graceful=False)
    ]


def test_containers_of_calls_are_what_modal_lists_for_the_last_calls_of_the_function(
    modal_itself: ModalStandIn,
) -> None:
    modal_itself.calls = [
        api_pb2.FunctionCallInputInfo(function_call_id="fc-1", container_id="ta-1"),
        api_pb2.FunctionCallInputInfo(function_call_id="fc-2", container_id=""),
        api_pb2.FunctionCallInputInfo(function_call_id="fc-3", container_id="ta-3"),
        api_pb2.FunctionCallInputInfo(function_call_id="fc-1", container_id="ta-4"),
    ]

    listed = containers_of_calls("fu-of-the-job", 20)

    assert listed == {"fc-1": {"ta-1", "ta-4"}, "fc-3": {"ta-3"}}
    assert modal_itself.asked == [
        api_pb2.FunctionCallFetchRequest(
            function_id="fu-of-the-job",
            tail=api_pb2.FunctionCallFetchRequest.Tail(count=20),
        )
    ]


class AsksLater:
    def __init__(self) -> None:
        self.asked: list[Callable[[], object]] = []

    def __call__(self, work: Callable[[], object]) -> None:
        self.asked.append(work)

    def does_it(self) -> None:
        while self.asked:
            self.asked.pop(0)()


def test_look_asks_nothing_of_modal_on_the_thread_that_renders() -> None:
    job = Job(chunks=1)
    job.workers.beside = later = AsksLater()
    asked_of_modal = []
    job.workers.listed_by_modal = lambda: (
        asked_of_modal.append("the list") or {FIRST: {"ta-1"}}
    )
    job.goes_out(FIRST)
    job.ends(FIRST)

    job.look_later()
    job.workers.stop_all()

    assert asked_of_modal == [] and job.stopped == []
    later.does_it()
    assert asked_of_modal == ["the list", "the list"]
    assert job.stopped == ["ta-1"]


def test_containers_of_calls_that_were_ended_are_stopped_when_the_wait_for_them_is_over() -> (
    None
):
    """And those alone, though other work was asked beside and is not done."""
    job = Job(chunks=3)
    job.workers.beside = later = AsksLater()
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.goes_out(THIRD, to="ta-3")
    job.workers.taken_back([SECOND])
    job.workers.withdrawn(THIRD)
    job.ends(FIRST)
    job.workers.stop_all()

    job.workers.stop_those_ended([SECOND, THIRD])

    assert sorted(job.stopped) == ["ta-2", "ta-3"]
    assert len(later.asked) == 2
    later.does_it()
    assert sorted(job.stopped) == ["ta-1", "ta-2", "ta-3"]
    assert not job.workers.leaves_some


def test_container_of_an_ended_call_that_was_not_taken_back_before_is_stopped_in_the_wait() -> (
    None
):
    """Such a call is no chunk that renders, though no result of it came."""
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)

    job.workers.stop_those_ended([SECOND])

    assert job.stopped == ["ta-2"]


def test_wait_for_the_containers_of_ended_calls_asks_modal_for_its_list_once() -> None:
    job = Job(chunks=2)
    asked_of_modal = []
    job.workers.listed_by_modal = lambda: (
        asked_of_modal.append("the list") or {FIRST: {"ta-1"}, SECOND: {"ta-2"}}
    )
    job.goes_out(FIRST)
    job.goes_out(SECOND)
    job.workers.withdrawn(SECOND)

    job.workers.stop_those_ended([SECOND])

    assert asked_of_modal == ["the list"]
    assert job.stopped == ["ta-2"]


def test_wait_for_the_containers_of_ended_calls_ends_after_its_seconds() -> None:
    job = Job(chunks=2)
    let_go = threading.Event()
    job.workers.stop = lambda container: let_go.wait()
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.workers.withdrawn(SECOND)
    threading.Timer(2, let_go.set).start()

    began = time.monotonic()
    job.workers.stop_those_ended([SECOND], seconds=0.05)

    assert 0.05 <= time.monotonic() - began < 2
    let_go.set()


def test_container_that_is_being_stopped_beside_is_stopped_when_the_wait_for_it_is_over() -> (
    None
):
    job = Job(chunks=2)
    under_way, let_go = threading.Event(), threading.Event()
    in_turn: list[str] = []

    def stop(container: str) -> None:
        under_way.set()
        let_go.wait()
        in_turn.append(f"{container} is stopped")

    job.workers.stop = stop
    job.workers.beside = beside = Beside()
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.workers.taken_back([SECOND])
    under_way.wait()
    threading.Timer(0.05, let_go.set).start()

    job.workers.stop_those_ended([SECOND])
    in_turn.append("the wait is over")

    assert in_turn == ["ta-2 is stopped", "the wait is over"]
    beside.wait()


def test_call_taken_back_asks_nothing_of_modal_on_the_thread_that_renders() -> None:
    job = Job(chunks=2)
    job.workers.beside = later = AsksLater()
    asked_of_modal = []
    job.workers.listed_by_modal = lambda: (
        asked_of_modal.append("the list") or {FIRST: {"ta-1"}, SECOND: {"ta-2"}}
    )
    job.goes_out(FIRST)
    job.goes_out(SECOND)

    job.workers.taken_back([SECOND])

    assert asked_of_modal == [] and job.stopped == []
    later.does_it()
    assert asked_of_modal == ["the list"]
    assert job.stopped == ["ta-2"]


def test_look_is_not_asked_for_again_while_the_one_before_is_under_way() -> None:
    job = Job(chunks=1)
    job.workers.beside = later = AsksLater()
    job.goes_out(FIRST, to="ta-1")

    job.look_later()
    job.look_later()
    assert len(later.asked) == 1

    later.does_it()
    job.ends(FIRST)
    job.look_later()
    assert len(later.asked) == 1


def test_containers_with_no_chunk_left_are_stopped_at_the_same_time() -> None:
    job = Job(chunks=3)
    both_under_way = threading.Barrier(3, timeout=5)
    stopped = []

    def stop(container: str) -> None:
        both_under_way.wait()
        stopped.append(container)

    job.workers.stop = stop
    for call, container in ((FIRST, "ta-1"), (SECOND, "ta-2"), (THIRD, "ta-3")):
        job.goes_out(call, to=container)

    job.workers.stop_all()

    assert sorted(stopped) == ["ta-1", "ta-2", "ta-3"]
    assert job.told == [
        f"the worker container {container} has no chunk left and is stopped"
        for container in ("ta-1", "ta-2", "ta-3")
    ]


def test_work_beside_is_done_on_another_thread_one_piece_after_the_other() -> None:
    beside = Beside()
    done: list[tuple[str, bool]] = []
    here = threading.current_thread()

    def piece(name: str) -> None:
        time.sleep(0.02 if name == "first" else 0)
        done.append((name, threading.current_thread() is here))

    beside(lambda: piece("first"))
    beside(lambda: piece("second"))
    beside.wait()

    assert done == [("first", False), ("second", False)]


def test_wait_for_work_beside_ends_after_its_seconds_although_the_work_goes_on() -> (
    None
):
    beside = Beside()
    let_go = threading.Event()
    beside(let_go.wait)

    began = time.monotonic()
    beside.wait(0.05)

    assert 0.05 <= time.monotonic() - began < 2
    let_go.set()


def test_work_beside_that_fails_does_not_stop_the_work_after_it() -> None:
    beside = Beside()
    done = []

    def fails() -> None:
        raise RuntimeError("Modal did not answer")

    beside(fails)
    beside(lambda: done.append("the next piece"))
    beside.wait()

    assert done == ["the next piece"]


class CountsLists(Job):
    def __init__(self, chunks: int) -> None:
        super().__init__(chunks)
        self.lists = 0
        self.workers.listed_by_modal = self.listed

    def listed(self) -> dict[str, set[str]]:
        self.lists += 1
        return dict(self.listed_by_modal)

    def look_after(self, seconds: float) -> None:
        self.now += seconds
        self.workers.look()


def test_modal_is_not_asked_again_until_a_call_has_ended_once_it_named_every_container() -> (
    None
):
    job = CountsLists(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")

    for _ in range(20):
        job.look_later()
    assert job.lists == 1

    job.ends(FIRST)
    for _ in range(20):
        job.look_later()

    assert job.lists == 2
    assert job.stopped == ["ta-1"]


def test_free_container_is_stopped_half_a_second_after_modal_names_the_busy_one() -> (
    None
):
    job = CountsLists(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.ends(FIRST)
    job.goes_out(SECOND)

    job.workers.look()
    job.look_after(LOOK_SECONDS)
    assert job.lists == 2 and job.stopped == []

    job.listed_by_modal[SECOND] = {"ta-2"}
    job.look_after(LOOK_SECONDS / 2)
    assert job.stopped == []
    job.look_after(LOOK_SECONDS / 2)

    assert LOOK_SECONDS == 0.5
    assert job.stopped == ["ta-1"]


def test_modal_is_asked_less_often_when_its_list_stays_behind_for_long() -> None:
    job = CountsLists(chunks=1)
    job.goes_out(FIRST)

    job.workers.look()
    for _ in range(int(LIST_IS_BEHIND_SECONDS / LOOK_SECONDS)):
        job.look_after(LOOK_SECONDS)
    twice_a_second = job.lists
    for _ in range(int(20 / LOOK_SECONDS)):
        job.look_after(LOOK_SECONDS)

    assert twice_a_second == 1 + LIST_IS_BEHIND_SECONDS / LOOK_SECONDS - 1
    assert job.lists - twice_a_second == 20 / LATER_LOOK_SECONDS


def test_list_that_modal_refuses_is_not_asked_for_again_until_a_call_has_ended() -> (
    None
):
    job = CountsLists(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    asked = []

    def refused() -> dict[str, set[str]]:
        asked.append("the list")
        raise RuntimeError("Received :status = '401'")

    job.workers.listed_by_modal = refused

    for _ in range(20):
        job.look_later()
    assert asked == ["the list"]

    job.ends(FIRST)
    for _ in range(20):
        job.look_later()

    assert asked == ["the list"] * 2
    assert job.stopped == []


def test_container_that_takes_a_withdrawn_call_is_stopped_when_modal_is_asked_again() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.workers.withdrawn(SECOND)
    job.listed_by_modal[SECOND] = {"ta-2"}

    job.now += ASK_AGAIN_SECONDS - 1
    job.workers.look_for_those_taken_late()
    assert job.stopped == [] and job.workers.taken_late() == {}

    job.now += 1
    job.workers.look_for_those_taken_late()

    assert ASK_AGAIN_SECONDS == 20
    assert job.stopped == ["ta-2"]
    assert job.told == ["the worker container ta-2 has no chunk left and is stopped"]
    assert job.workers.taken_late() == {SECOND: came_alone("ta-2")}
    assert job.workers.taken_late() == {}


def test_container_that_takes_a_call_modal_named_none_for_when_it_was_taken_back_is_stopped() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.goes_out(THIRD, to="ta-3")
    job.workers.taken_back([SECOND, THIRD])
    assert job.stopped == ["ta-3"]
    job.listed_by_modal[SECOND] = {"ta-2"}

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()

    assert job.stopped == ["ta-3", "ta-2"]
    assert job.workers.taken_late() == {SECOND: came_alone("ta-2")}


def test_withdrawn_call_stays_a_call_of_the_job_whose_container_is_stopped_at_the_end() -> (
    None
):
    job = Job(chunks=2)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.workers.withdrawn(SECOND)
    job.goes_out(THIRD, to="ta-3")
    job.listed_by_modal[SECOND] = {"ta-2"}

    job.ends(FIRST)
    job.look_later()
    assert job.stopped == ["ta-1", "ta-2"]

    job.workers.stop_all()
    assert job.stopped == ["ta-1", "ta-2", "ta-3"]


def asks_of(job: Job) -> list[float]:
    asked: list[float] = []
    listed = job.workers.listed_by_modal

    def counted() -> dict[str, set[str]]:
        asked.append(job.now)
        return listed()

    job.workers.listed_by_modal = counted
    return asked


def test_modal_is_asked_again_after_twice_as_long_each_time_and_six_times_in_all() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.workers.withdrawn(SECOND)
    asked = asks_of(job)

    for _ in range(2000):
        job.now += 1
        job.workers.look_for_those_taken_late()

    assert ASKS_AGAIN == 6
    assert asked == [20, 40, 80, 160, 320, 640]
    assert job.stopped == [] and job.workers.taken_late() == {}


def test_modal_is_not_asked_again_for_a_call_it_named_a_container_for() -> None:
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.workers.taken_back([SECOND])
    asked = asks_of(job)

    job.now += 1000
    job.workers.look_for_those_taken_late()

    assert asked == []
    assert job.workers.taken_late() == {}


def test_container_found_late_is_not_asked_for_again() -> None:
    job = Job(chunks=3)
    job.goes_out(FIRST)
    job.workers.withdrawn(FIRST)
    job.listed_by_modal[FIRST] = {"ta-1"}
    asked = asks_of(job)

    for _ in range(200):
        job.now += 1
        job.workers.look_for_those_taken_late()

    assert asked == [20]
    assert job.stopped == ["ta-1"]


def test_container_that_took_a_cancelled_call_and_now_holds_one_that_renders_is_a_worker_and_is_not_stopped() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST)
    job.workers.withdrawn(FIRST)
    job.goes_out(SECOND, to="ta-1")
    job.listed_by_modal[FIRST] = {"ta-1"}

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()

    assert job.stopped == []
    assert job.workers.taken_late() == {FIRST: NO_CONTAINER_CAME_ALONE}


def test_worker_that_takes_a_cancelled_call_after_its_chunk_is_done_is_a_worker_and_is_left_alone() -> (
    None
):
    """The look for free containers stops it when the job has nothing left for it."""
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.ends(FIRST)
    job.goes_out(SECOND)
    job.workers.withdrawn(SECOND)
    job.listed_by_modal[SECOND] = {"ta-1"}

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()

    assert job.stopped == []
    assert job.workers.taken_late() == {SECOND: NO_CONTAINER_CAME_ALONE}


def test_container_modal_listed_for_a_chunk_before_is_a_worker_when_its_chunk_has_left_the_list() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.workers.withdrawn(SECOND)
    job.workers.listed_for_this_job()
    del job.listed_by_modal[FIRST]
    job.listed_by_modal[SECOND] = {"ta-1"}

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()

    assert job.stopped == []
    assert job.workers.taken_late() == {SECOND: NO_CONTAINER_CAME_ALONE}


def test_container_of_a_call_that_was_withdrawn_is_no_worker_for_having_taken_it() -> (
    None
):
    """A call counts for a worker while it is out for a chunk, not once it was ended."""
    job = Job(chunks=3)
    job.goes_out(FIRST)
    job.goes_out(SECOND)
    job.workers.withdrawn(FIRST)
    job.workers.withdrawn(SECOND)
    job.listed_by_modal[FIRST] = {"ta-9"}
    job.workers.listed_for_this_job()
    job.listed_by_modal[SECOND] = {"ta-9"}

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()

    assert job.stopped == ["ta-9"]
    assert job.workers.taken_late() == {
        FIRST: came_alone("ta-9"),
        SECOND: came_alone("ta-9"),
    }


def test_container_that_came_for_a_cancelled_call_is_left_while_a_chunk_waits_for_its_card() -> (
    None
):
    """That chunk's call is what it takes next. It is told all the same."""
    job = Job(chunks=3)
    job.goes_out(FIRST, card="fast")
    job.goes_out(SECOND, card="fast")
    job.workers.withdrawn(SECOND)
    job.listed_by_modal[SECOND] = {"ta-2"}

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()

    assert job.stopped == []
    assert job.workers.taken_late() == {SECOND: came_alone("ta-2", left=True)}


@pytest.mark.parametrize(
    "the_other_call",
    [
        "waits for another card",
        "has a container",
        "is done",
        "is done and was never listed",
        "was withdrawn",
    ],
)
def test_container_that_came_for_a_cancelled_call_is_stopped_when_no_chunk_waits_for_its_card(
    the_other_call: str,
) -> None:
    job = Job(chunks=3)
    if the_other_call == "waits for another card":
        job.goes_out(FIRST, card="slow")
    elif the_other_call == "is done and was never listed":
        job.goes_out(FIRST, card="fast")
    else:
        job.goes_out(FIRST, to="ta-1", card="fast")
    if the_other_call.startswith("is done"):
        job.ends(FIRST)
    if the_other_call == "was withdrawn":
        del job.listed_by_modal[FIRST]
        job.workers.withdrawn(FIRST)
    job.goes_out(SECOND, card="fast")
    job.workers.withdrawn(SECOND)
    job.listed_by_modal[SECOND] = {"ta-2"}

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()

    assert job.stopped == ["ta-2"]
    assert job.workers.taken_late() == {SECOND: came_alone("ta-2")}


def test_list_that_modal_does_not_give_when_asked_again_stops_nothing_and_is_asked_for_later() -> (
    None
):
    job = Job(chunks=3)
    job.goes_out(FIRST)
    job.workers.withdrawn(FIRST)
    listed = {FIRST: {"ta-1"}}
    answers: list[object] = [RuntimeError("Received :status = '401'"), listed]

    def at_first_none() -> dict[str, set[str]]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    job.workers.listed_by_modal = at_first_none

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()
    assert job.stopped == [] and job.workers.leaves_some
    job.now += ASK_AGAIN_SECONDS - 1
    job.workers.look_for_those_taken_late()
    assert len(answers) == 1

    job.now += 1
    job.workers.look_for_those_taken_late()

    assert job.stopped == ["ta-1"]
    assert job.workers.taken_late() == {FIRST: came_alone("ta-1")}


def test_asking_again_asks_nothing_of_modal_on_the_thread_that_renders() -> None:
    job = Job(chunks=2)
    job.workers.beside = later = AsksLater()
    job.goes_out(FIRST)
    job.workers.withdrawn(FIRST)
    job.listed_by_modal[FIRST] = {"ta-1"}
    asked = asks_of(job)

    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()
    job.now += 1000
    job.workers.look_for_those_taken_late()

    assert asked == [] and job.stopped == [] and len(later.asked) == 1
    later.does_it()
    assert len(asked) == 1 and job.stopped == ["ta-1"]


def test_call_that_is_not_out_is_not_withdrawn() -> None:
    job = Job(chunks=2)
    job.listed_by_modal["fc-of-another-job"] = {"ta-9"}

    job.workers.withdrawn("fc-of-another-job")
    job.now += ASK_AGAIN_SECONDS
    job.workers.look_for_those_taken_late()
    job.workers.stop_all()

    assert job.stopped == []
