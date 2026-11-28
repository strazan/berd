import pytest
from modal_proto import api_pb2

from blendercloud.backends import modal_containers
from blendercloud.backends.chunk_calls import ChunkCall
from blendercloud.backends.modal_containers import (
    LOOK_SECONDS,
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

    def goes_out(self, call: str, to: str | None = None) -> None:
        self.calls[call] = CallStandIn()
        self.watched_calls[call] = self.workers.watched(call, self.calls[call])
        if to:
            self.listed_by_modal[call] = {to}

    def ends(self, call: str) -> None:
        self.calls[call].result = ["rendered"]
        self.watched_calls[call].get(timeout=0)

    def look_later(self) -> None:
        self.now += LOOK_SECONDS
        self.workers.look()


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
