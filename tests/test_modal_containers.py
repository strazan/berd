import pytest
from modal_proto import api_pb2

from blendercloud.backends import modal_containers
from blendercloud.backends.chunk_calls import ChunkCall
from blendercloud.backends.modal_containers import (
    CONTAINER_VARIABLE,
    LOOK_SECONDS,
    WorkersOfAJob,
    stop_container,
    this_container,
)
from blendercloud.core.job import Chunk

FIRST, SECOND, THIRD = Chunk(1, 8), Chunk(9, 16), Chunk(17, 24)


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
    def __init__(self, *chunks: Chunk) -> None:
        self.started_by: dict[Chunk, str] = {}
        self.stopped: list[str] = []
        self.told: list[str] = []
        self.now = 0.0
        self.workers = WorkersOfAJob(
            chunks,
            self.started_by.get,
            self.stopped.append,
            self.told.append,
            lambda: self.now,
        )
        self.calls: dict[Chunk, CallStandIn] = {}
        self.watched_calls: dict[Chunk, ChunkCall] = {}

    def goes_out(self, chunk: Chunk, to: str | None = None) -> None:
        self.calls[chunk] = CallStandIn()
        self.watched_calls[chunk] = self.workers.watched(chunk, self.calls[chunk])
        if to:
            self.started_by[chunk] = to

    def ends(self, chunk: Chunk) -> None:
        self.calls[chunk].result = [chunk.start]
        self.watched_calls[chunk].get(timeout=0)

    def look_later(self) -> None:
        self.now += LOOK_SECONDS
        self.workers.look()


def test_container_is_named_by_the_variable_modal_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(CONTAINER_VARIABLE, "ta-1")
    assert this_container() == "ta-1"
    monkeypatch.delenv(CONTAINER_VARIABLE)
    assert this_container() == ""


def test_no_container_is_stopped_while_a_chunk_has_not_gone_out() -> None:
    job = Job(FIRST, SECOND, THIRD)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)

    job.look_later()

    assert job.stopped == []


def test_no_container_is_stopped_while_no_worker_has_started_on_a_chunk() -> None:
    job = Job(FIRST, SECOND)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND)
    job.ends(FIRST)

    job.look_later()

    assert job.stopped == []


def test_container_that_holds_no_chunk_that_renders_is_stopped() -> None:
    job = Job(FIRST, SECOND, THIRD)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)
    job.goes_out(THIRD, to="ta-3")

    job.look_later()

    assert job.stopped == ["ta-1"]
    assert job.told == ["the worker container ta-1 has no chunk left and is stopped"]


def test_container_that_took_a_later_chunk_too_is_not_stopped() -> None:
    job = Job(FIRST, SECOND, THIRD)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)
    job.goes_out(THIRD, to="ta-1")

    job.look_later()

    assert job.stopped == []


def test_container_is_stopped_when_its_last_chunk_has_ended_and_only_once() -> None:
    job = Job(FIRST, SECOND)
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


def test_container_that_took_over_a_chunk_modal_tries_again_is_not_stopped() -> None:
    job = Job(FIRST, SECOND)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)
    job.look_later()
    assert job.stopped == ["ta-1"]

    job.started_by[SECOND] = "ta-3"
    job.look_later()
    assert job.stopped == ["ta-1"]

    job.ends(SECOND)
    job.look_later()

    assert job.stopped == ["ta-1", "ta-3"]


def test_containers_are_looked_for_no_more_often_than_every_two_seconds() -> None:
    job = Job(FIRST)
    job.goes_out(FIRST, to="ta-1")
    job.workers.look()
    job.ends(FIRST)

    job.now += LOOK_SECONDS / 2
    job.workers.look()
    assert job.stopped == []

    job.now += LOOK_SECONDS / 2
    job.workers.look()
    assert job.stopped == ["ta-1"]


def test_every_container_that_started_on_a_chunk_is_stopped_at_the_end() -> None:
    job = Job(FIRST, SECOND, THIRD)
    job.goes_out(FIRST, to="ta-1")
    job.goes_out(SECOND, to="ta-2")
    job.ends(FIRST)

    job.workers.stop_all()
    job.workers.stop_all()

    assert job.stopped == ["ta-1", "ta-2"]


def test_chunk_whose_worker_did_not_say_its_container_stops_nothing() -> None:
    job = Job(FIRST)
    job.goes_out(FIRST)
    job.ends(FIRST)

    job.look_later()
    job.workers.stop_all()

    assert job.stopped == []


def test_stop_that_modal_refuses_is_told_and_the_other_containers_are_stopped() -> None:
    job = Job(FIRST, SECOND)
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


def test_containers_that_cannot_be_read_at_the_end_are_told_and_nothing_is_raised() -> (
    None
):
    job = Job(FIRST)
    job.goes_out(FIRST, to="ta-1")

    def cannot_be_read(chunk: Chunk) -> str | None:
        raise OSError("the Volume is gone")

    job.workers.container_of = cannot_be_read

    job.workers.stop_all()

    assert job.stopped == []
    assert job.told == [
        "the containers of the job could not be read: the Volume is gone"
    ]


def test_watched_call_gives_the_result_and_the_cancel_of_its_call() -> None:
    job = Job(FIRST)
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


def test_container_is_stopped_at_once_through_the_request_modals_own_command_makes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = []

    class Stub:
        async def ContainerStop(self, request: api_pb2.ContainerStopRequest) -> None:
            asked.append(request)

    class Client:
        _stub = Stub()

    async def from_env() -> Client:
        return Client()

    monkeypatch.setattr(modal_containers._Client, "from_env", from_env)

    stop_container("ta-1")

    assert asked == [api_pb2.ContainerStopRequest(task_id="ta-1", graceful=False)]
