from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from modal_proto import api_pb2

from berd.backends import worker_cores
from berd.backends.worker_cores import (
    CORES_NOT_READ,
    EVERY_SECONDS,
    Cores,
    MeasuredCores,
    cores_of,
    width_for,
)

THE_PROBE = Cores(asked_for=1400.0, used=1343.0)
BILLED_IN_THE_PROBE = 2268.0


def test_container_is_counted_at_the_cores_it_asks_for_and_what_the_containers_used() -> (
    None
):
    """Two containers that ask for 4 cores lived 350 seconds together and used 1,343 core-seconds."""
    cores = THE_PROBE.of_a_container(asks_for=4.0, at_most=20.0)

    assert cores == pytest.approx(4.0 + 1343.0 / 350.0)
    assert cores == pytest.approx(7.84, abs=0.01)


def test_what_is_counted_is_never_below_what_modal_billed_where_the_larger_sum_is() -> (
    None
):
    """The probe: one container busy while the other was idle, and then the other way round."""
    lived = THE_PROBE.asked_for / 4.0
    counted = lived * THE_PROBE.of_a_container(4.0, 20.0)
    larger_sum_of_each_minute = 60 * (15.33 + 8.0 + 7.33)

    assert counted == pytest.approx(THE_PROBE.asked_for + THE_PROBE.used)
    assert larger_sum_of_each_minute < BILLED_IN_THE_PROBE < counted
    assert counted / BILLED_IN_THE_PROBE == pytest.approx(1.21, abs=0.01)


@pytest.mark.parametrize(
    ("used", "cores"),
    [(0.0, 4.0), (400.0, 8.0), (1600.0, 20.0), (2000.0, 20.0)],
    ids=["idle", "as much as asked for", "all it may use", "more than that"],
)
def test_container_counts_between_what_it_asks_for_and_what_it_may_use(
    used: float, cores: float
) -> None:
    assert Cores(400.0, used).of_a_container(4.0, 20.0) == cores


def test_no_cores_are_told_for_a_container_while_modal_has_told_of_none() -> None:
    assert Cores().of_a_container(4.0, 20.0) is None
    assert Cores(0.0, 12.0).of_a_container(4.0, 20.0) is None


def test_cores_of_two_functions_are_added() -> None:
    assert Cores(400.0, 100.0) + Cores(80.0, 20.5) == Cores(480.0, 120.5)


@pytest.mark.parametrize(
    ("seconds", "width"),
    [
        (90.0, 60),
        (400 * 60.0, 60),
        (400 * 60.0 + 1, 120),
        (24 * 3600.0, 240),
        (400 * 86400.0 * 2, 86400),
    ],
    ids=[
        "a short job",
        "400 minutes",
        "a second more",
        "a day",
        "longer than Modal keeps",
    ],
)
def test_minutes_are_asked_for_as_long_as_they_are_no_more_than_400_points(
    seconds: float, width: int
) -> None:
    assert width_for(seconds) == width


class ModalStandIn:
    def __init__(self, answer: api_pb2.FunctionGetMetricsResponse) -> None:
        self.asked: list[api_pb2.FunctionGetMetricsRequest] = []
        self.answer = answer

    async def FunctionGetMetrics(
        self, request: api_pb2.FunctionGetMetricsRequest
    ) -> api_pb2.FunctionGetMetricsResponse:
        self.asked.append(request)
        return self.answer


def modal_answers(
    monkeypatch: pytest.MonkeyPatch, answer: api_pb2.FunctionGetMetricsResponse
) -> ModalStandIn:
    stand_in = ModalStandIn(answer)

    class Client:
        _stub = stand_in

    async def from_env() -> Client:
        return Client()

    monkeypatch.setattr(worker_cores._Client, "from_env", from_env)
    return stand_in


def series(name: str, values: list[float]) -> api_pb2.FunctionMetricSeries:
    return api_pb2.FunctionMetricSeries(
        name=name, points=[api_pb2.FunctionMetricPoint(value=value) for value in values]
    )


def stamp(moment: datetime) -> Timestamp:
    made = Timestamp()
    made.FromDatetime(moment)
    return made


def test_cores_of_a_function_are_the_minutes_modal_tells_for_it_added_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The three minutes of the probe of 30 November 2026."""
    modal = modal_answers(
        monkeypatch,
        api_pb2.FunctionGetMetricsResponse(
            bucket_secs=60,
            series=[
                series("cpu_requested_avg", [8.0, 8.0, 7.33]),
                series("cpu_usage_avg", [15.33, 6.33, 0.72]),
                series("another", [100.0]),
            ],
        ),
    )
    began = datetime(2026, 11, 30, 21, 31, 57, tzinfo=UTC)
    now = datetime(2026, 11, 30, 21, 34, 30, tzinfo=UTC)

    cores = cores_of("fu-of-the-job", began.timestamp(), now.timestamp())

    assert cores.asked_for == pytest.approx(60 * 23.33)
    assert cores.used == pytest.approx(60 * 22.38)
    assert modal.asked == [
        api_pb2.FunctionGetMetricsRequest(
            function_id="fu-of-the-job",
            since=stamp(began),
            until=stamp(datetime(2026, 11, 30, 21, 35, 30, tzinfo=UTC)),
            bucket_secs=60,
            groups=["cpu"],
        )
    ]


def test_cores_of_a_function_modal_tells_nothing_of_are_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modal_answers(monkeypatch, api_pb2.FunctionGetMetricsResponse(bucket_secs=60))

    assert cores_of("fu-of-the-job", 1_796_000_000.0, 1_796_000_100.0) == Cores()


def test_wider_minutes_are_asked_for_and_added_up_for_a_long_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modal = modal_answers(
        monkeypatch,
        api_pb2.FunctionGetMetricsResponse(
            bucket_secs=240,
            series=[series("cpu_requested_avg", [4.0]), series("cpu_usage_avg", [1.0])],
        ),
    )
    began = 1_796_000_000.0

    cores = cores_of("fu-of-the-job", began, began + 24 * 3600)

    assert cores == Cores(asked_for=960.0, used=240.0)
    [asked] = modal.asked
    assert asked.bucket_secs == 240
    assert asked.until == stamp(datetime.fromtimestamp(began + 24 * 3600 + 240, UTC))


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Modal:
    """Stands in for what Modal measured: an answer for each function, or a failure."""

    def __init__(self, cores: dict[str, Cores] | Exception) -> None:
        self.cores = cores
        self.asked: list[tuple[str, float, float]] = []

    def __call__(self, function: str, since: float, until: float) -> Cores:
        self.asked.append((function, since, until))
        if isinstance(self.cores, Exception):
            raise self.cores
        return self.cores[function]


def measured(modal: Modal, clock: Clock, **settings: object) -> MeasuredCores:
    return MeasuredCores(
        modal, 1000.0, clock, now=lambda: 1000.0 + clock.now, **settings
    )


def test_modal_is_asked_at_the_first_look_and_its_answer_is_given_at_the_next_once() -> (
    None
):
    clock, modal = Clock(), Modal({"fu-a": Cores(40.0, 10.0)})
    cores = measured(modal, clock)

    at_the_first_look = cores.look(["fu-a"])
    clock.now = 1.0
    at_the_next = cores.look(["fu-a"])
    after_that = cores.look(["fu-a"])

    assert at_the_first_look is None
    assert at_the_next == Cores(40.0, 10.0)
    assert after_that is None
    assert modal.asked == [("fu-a", 1000.0, 1000.0)]


def test_modal_is_asked_every_ten_seconds_from_when_the_job_began_to_now() -> None:
    clock, modal = Clock(), Modal({"fu-a": Cores(40.0, 10.0)})
    cores = measured(modal, clock)
    assert EVERY_SECONDS == 10

    for at in (0.0, 5.0, 9.9, 10.0, 19.9, 20.0):
        clock.now = at
        cores.look(["fu-a"])

    assert modal.asked == [
        ("fu-a", 1000.0, 1000.0),
        ("fu-a", 1000.0, 1010.0),
        ("fu-a", 1000.0, 1020.0),
    ]


def test_cores_of_every_function_of_the_job_are_asked_for_and_added() -> None:
    clock = Clock()
    modal = Modal(
        {"fu-in-regions": Cores(400.0, 100.0), "fu-anywhere": Cores(80.0, 60.0)}
    )
    cores = measured(modal, clock)

    cores.look(["fu-in-regions", "fu-anywhere"])

    assert cores.look(["fu-in-regions", "fu-anywhere"]) == Cores(480.0, 160.0)
    assert [function for function, _, _ in modal.asked] == [
        "fu-in-regions",
        "fu-anywhere",
    ]


def test_modal_is_not_asked_while_the_job_has_made_no_function() -> None:
    clock, modal = Clock(), Modal({"fu-a": Cores(40.0, 10.0)})
    cores = measured(modal, clock)

    without_a_function = [cores.look([]), cores.look([])]
    clock.now = 3.0
    cores.look(["fu-a"])

    assert without_a_function == [None, None]
    assert modal.asked == [("fu-a", 1000.0, 1003.0)]


def test_modal_is_asked_beside_the_thread_that_looks() -> None:
    clock, modal = Clock(), Modal({"fu-a": Cores(40.0, 10.0)})
    put_off: list[Callable[[], object]] = []
    cores = measured(modal, clock, beside=put_off.append)

    while_it_is_put_off = [cores.look(["fu-a"]), cores.look(["fu-a"])]
    clock.now = 30.0
    not_asked_again_meanwhile = cores.look(["fu-a"])
    asked_before = list(modal.asked)
    put_off.pop()()

    assert while_it_is_put_off == [None, None]
    assert (not_asked_again_meanwhile, asked_before, put_off) == (None, [], [])
    assert cores.look(["fu-a"]) == Cores(40.0, 10.0)


def test_only_the_newest_answer_is_given() -> None:
    clock, modal = Clock(), Modal({"fu-a": Cores(40.0, 10.0)})
    put_off: list[Callable[[], object]] = []
    cores = measured(modal, clock, beside=put_off.append)

    cores.look(["fu-a"])
    put_off.pop()()
    clock.now = 10.0
    modal.cores = {"fu-a": Cores(80.0, 30.0)}
    cores.ask(["fu-a"])

    assert cores.look(["fu-a"]) == Cores(80.0, 30.0)
    assert cores.look(["fu-a"]) is None


def test_ask_that_fails_gives_no_answer_and_is_told_once_until_one_succeeds() -> None:
    clock, modal = Clock(), Modal(PermissionError("not for this function"))
    told: list[str] = []
    cores = measured(modal, clock, tell=told.append)

    answers = []
    for at in (0.0, 10.0, 20.0):
        clock.now = at
        answers.append(cores.look(["fu-a"]))
    modal.cores = {"fu-a": Cores(40.0, 10.0)}
    clock.now = 30.0
    answers.append(cores.look(["fu-a"]))
    clock.now = 40.0
    answers.append(cores.look(["fu-a"]))
    modal.cores = OSError("Modal did not answer")
    clock.now = 50.0
    cores.look(["fu-a"])

    assert answers == [None, None, None, None, Cores(40.0, 10.0)]
    assert told == [
        f"{CORES_NOT_READ} PermissionError('not for this function')",
        f"{CORES_NOT_READ} OSError('Modal did not answer')",
    ]
    assert len(modal.asked) == 6


def test_answer_for_one_function_is_not_given_when_another_cannot_be_read() -> None:
    class OneFails(Modal):
        def __call__(self, function: str, since: float, until: float) -> Cores:
            if function == "fu-anywhere":
                raise OSError("Modal did not answer")
            return Cores(400.0, 100.0)

    clock = Clock()
    cores = measured(OneFails({}), clock)

    cores.look(["fu-in-regions", "fu-anywhere"])

    assert cores.look(["fu-in-regions", "fu-anywhere"]) is None
