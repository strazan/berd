from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest
from google.protobuf.timestamp_pb2 import Timestamp
from modal_proto import api_pb2

from berd.backends import worker_cores
from berd.backends.worker_cores import (
    CORES_NOT_READ,
    EVERY_SECONDS,
    LOOKS_BACK_SECONDS,
    SETTLED_SECONDS,
    Cores,
    MeasuredCores,
    Minute,
    cores_of,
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


class ModalStandIn:
    """Stands in for Modal: the minutes it has, given for the times it is asked for."""

    def __init__(self, minutes: dict[datetime, tuple[float, float]]) -> None:
        self.asked: list[api_pb2.FunctionGetMetricsRequest] = []
        self.minutes = minutes

    async def FunctionGetMetrics(
        self, request: api_pb2.FunctionGetMetricsRequest
    ) -> api_pb2.FunctionGetMetricsResponse:
        self.asked.append(request)
        since, until = request.since.ToSeconds(), request.until.ToSeconds()
        within = [
            (minute, cores)
            for minute, cores in self.minutes.items()
            if since - since % 60 <= minute.timestamp() < until - until % 60
        ]
        return api_pb2.FunctionGetMetricsResponse(
            bucket_secs=60,
            series=[
                api_pb2.FunctionMetricSeries(
                    name=name,
                    points=[
                        api_pb2.FunctionMetricPoint(
                            timestamp=stamp(minute), value=cores[place]
                        )
                        for minute, cores in within
                    ],
                )
                for place, name in enumerate(("cpu_requested_avg", "cpu_usage_avg"))
            ]
            + [api_pb2.FunctionMetricSeries(name="another")],
        )


def modal_has(
    monkeypatch: pytest.MonkeyPatch,
    minutes: dict[datetime, tuple[float, float]],
    stand_in: type[ModalStandIn] = ModalStandIn,
) -> ModalStandIn:
    modal = stand_in(minutes)

    class Client:
        _stub = modal

    async def from_env() -> Client:
        return Client()

    monkeypatch.setattr(worker_cores._Client, "from_env", from_env)
    return modal


def stamp(moment: datetime) -> Timestamp:
    made = Timestamp()
    made.FromDatetime(moment)
    return made


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 11, 30, hour, minute, second, tzinfo=UTC)


def the_minute(hour: int, minute: int) -> Minute:
    began = at(hour, minute).timestamp()
    return Minute(began, began + 60)


def test_cores_of_a_function_are_the_minutes_modal_tells_for_it_each_in_core_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The three minutes of the probe of 30 November 2026, and the one before them."""
    modal = modal_has(
        monkeypatch,
        {
            at(21, 31): (0.0, 0.0),
            at(21, 32): (8.0, 15.33),
            at(21, 33): (8.0, 6.33),
            at(21, 34): (7.33, 0.72),
        },
    )
    began, now = at(21, 31, 57), at(21, 34, 30)

    cores = cores_of("fu-of-the-job", began.timestamp(), now.timestamp())

    assert cores == {
        the_minute(21, 31): Cores(),
        the_minute(21, 32): Cores(pytest.approx(480.0), pytest.approx(919.8)),
        the_minute(21, 33): Cores(pytest.approx(480.0), pytest.approx(379.8)),
        the_minute(21, 34): Cores(pytest.approx(439.8), pytest.approx(43.2)),
    }
    assert modal.asked == [
        api_pb2.FunctionGetMetricsRequest(
            function_id="fu-of-the-job",
            since=stamp(began),
            until=stamp(at(21, 35, 30)),
            bucket_secs=60,
            groups=["cpu"],
        )
    ]


def test_cores_of_a_function_modal_tells_nothing_of_are_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modal_has(monkeypatch, {})

    assert cores_of("fu-of-the-job", 1_796_000_000.0, 1_796_000_100.0) == {}


class OnlyAskedFor(ModalStandIn):
    async def FunctionGetMetrics(
        self, request: api_pb2.FunctionGetMetricsRequest
    ) -> api_pb2.FunctionGetMetricsResponse:
        answer = await super().FunctionGetMetrics(request)
        del answer.series[1:]
        return answer


def test_minute_modal_tells_only_the_cores_asked_for_of_has_none_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modal_has(monkeypatch, {at(21, 32): (8.0, 15.33)}, OnlyAskedFor)

    cores = cores_of(
        "fu-of-the-job", at(21, 32).timestamp(), at(21, 32, 30).timestamp()
    )

    assert cores == {the_minute(21, 32): Cores(pytest.approx(480.0), 0.0)}


def test_job_longer_than_modal_gives_at_once_is_asked_for_in_parts_that_leave_no_minute_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A job that began at 08:13:18 and is asked for at 23:13:18: 901 minutes, 400 at once."""
    every_minute = {
        at(8, 13) + timedelta(minutes=place): (4.0, 1.0) for place in range(901)
    }
    modal = modal_has(monkeypatch, every_minute)
    began, now = at(8, 13, 18), at(23, 13, 18)

    cores = cores_of("fu-of-the-job", began.timestamp(), now.timestamp())

    assert len(cores) == 901
    assert set(cores.values()) == {Cores(240.0, 60.0)}
    assert [(asked.since, asked.until) for asked in modal.asked] == [
        (stamp(began), stamp(at(14, 53, 18))),
        (stamp(at(14, 53, 18)), stamp(at(21, 33, 18))),
        (stamp(at(21, 33, 18)), stamp(at(23, 14, 18))),
    ]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


BEGAN = 6000.0
LONG_AGO = Minute(BEGAN - 600.0, BEGAN - 540.0)
FIRST = Minute(BEGAN, BEGAN + 60.0)
SECOND = Minute(BEGAN + 60.0, BEGAN + 120.0)


class Modal:
    """Stands in for what Modal measured: the minutes of each function, or a failure."""

    def __init__(self, cores: dict[str, dict[Minute, Cores]] | Exception) -> None:
        self.cores = cores
        self.asked: list[tuple[str, float, float]] = []

    def __call__(
        self, function: str, since: float, until: float
    ) -> dict[Minute, Cores]:
        self.asked.append((function, since, until))
        if isinstance(self.cores, Exception):
            raise self.cores
        return dict(self.cores[function])


def measured(modal: Modal, clock: Clock, **settings: object) -> MeasuredCores:
    return MeasuredCores(modal, BEGAN, clock, now=lambda: BEGAN + clock.now, **settings)


def asked_at(
    second: float, cores: MeasuredCores, clock: Clock, *functions: str
) -> Cores | None:
    """What is given of an ask at that second of the job, to a look right after it."""
    clock.now = second
    cores.ask(list(functions) or ["fu-a"])
    return cores.look([])


def test_modal_is_asked_at_the_first_look_and_its_answer_is_given_at_the_next_once() -> (
    None
):
    clock, modal = Clock(), Modal({"fu-a": {LONG_AGO: Cores(40.0, 10.0)}})
    cores = measured(modal, clock)

    at_the_first_look = cores.look(["fu-a"])
    clock.now = 1.0
    at_the_next = cores.look(["fu-a"])
    after_that = cores.look(["fu-a"])

    assert at_the_first_look is None
    assert at_the_next == Cores(40.0, 10.0)
    assert after_that is None
    assert modal.asked == [("fu-a", BEGAN, BEGAN)]


def test_modal_is_asked_every_ten_seconds_from_when_the_job_began_to_now() -> None:
    clock, modal = Clock(), Modal({"fu-a": {LONG_AGO: Cores(40.0, 10.0)}})
    cores = measured(modal, clock)
    assert EVERY_SECONDS == 10

    for second in (0.0, 5.0, 9.9, 10.0, 19.9, 20.0):
        clock.now = second
        cores.look(["fu-a"])

    assert modal.asked == [
        ("fu-a", BEGAN, BEGAN),
        ("fu-a", BEGAN, BEGAN + 10.0),
        ("fu-a", BEGAN, BEGAN + 20.0),
    ]


def test_function_that_was_read_is_asked_for_the_minutes_modal_gives_at_once() -> None:
    """After 399 minutes the job's first minutes are asked for no more: they stand as they were kept."""
    clock = Clock()
    modal = Modal({"fu-a": {FIRST: Cores(240.0, 60.0)}, "fu-b": {}})
    cores = measured(modal, clock)
    assert LOOKS_BACK_SECONDS == 399 * 60

    asked_at(LOOKS_BACK_SECONDS - 5.0, cores, clock)
    modal.cores = {"fu-a": {}, "fu-b": {}}
    given = asked_at(LOOKS_BACK_SECONDS + 600.0, cores, clock, "fu-a", "fu-b")

    assert given == Cores(240.0, 60.0)
    assert modal.asked == [
        ("fu-a", BEGAN, BEGAN + LOOKS_BACK_SECONDS - 5.0),
        ("fu-a", BEGAN + 600.0, BEGAN + LOOKS_BACK_SECONDS + 600.0),
        ("fu-b", BEGAN, BEGAN + LOOKS_BACK_SECONDS + 600.0),
    ]


def test_minute_is_given_once_it_ended_a_minute_ago_and_not_before() -> None:
    clock = Clock()
    modal = Modal({"fu-a": {FIRST: Cores(240.0, 60.0), SECOND: Cores(200.0, 900.0)}})
    cores = measured(modal, clock)
    assert SETTLED_SECONDS == 60

    given = {
        second: asked_at(second, cores, clock)
        for second in (30.0, 61.0, 119.9, 120.0, 179.9, 180.0)
    }

    assert given == {
        30.0: Cores(),
        61.0: Cores(),
        119.9: Cores(),
        120.0: Cores(240.0, 60.0),
        179.9: Cores(240.0, 60.0),
        180.0: Cores(440.0, 960.0),
    }


def test_answer_of_nothing_after_an_answer_with_numbers_changes_nothing() -> None:
    clock = Clock()
    modal = Modal({"fu-a": {FIRST: Cores(240.0, 60.0)}})
    cores = measured(modal, clock)
    before = asked_at(130.0, cores, clock)

    modal.cores = {"fu-a": {}}
    with_no_minute = asked_at(140.0, cores, clock)
    modal.cores = {"fu-a": {FIRST: Cores()}}
    with_a_minute_of_nothing = asked_at(150.0, cores, clock)

    assert before == Cores(240.0, 60.0)
    assert with_no_minute == Cores(240.0, 60.0)
    assert with_a_minute_of_nothing == Cores(240.0, 60.0)


def test_lower_answer_after_a_higher_one_changes_nothing() -> None:
    clock = Clock()
    modal = Modal({"fu-a": {FIRST: Cores(240.0, 60.0)}})
    cores = measured(modal, clock)
    asked_at(130.0, cores, clock)

    modal.cores = {"fu-a": {FIRST: Cores(180.0, 12.0)}}

    assert asked_at(140.0, cores, clock) == Cores(240.0, 60.0)
    assert asked_at(900.0, cores, clock) == Cores(240.0, 60.0)


def test_higher_answer_for_an_old_minute_after_a_lower_one_is_taken() -> None:
    clock = Clock()
    modal = Modal({"fu-a": {FIRST: Cores(240.0, 60.0)}})
    cores = measured(modal, clock)
    asked_at(130.0, cores, clock)

    modal.cores = {"fu-a": {FIRST: Cores(240.0, 700.0)}}
    risen = asked_at(1500.0, cores, clock)
    modal.cores = {"fu-a": {FIRST: Cores(240.0, 60.0)}}
    lower_again = asked_at(1510.0, cores, clock)

    assert risen == Cores(240.0, 700.0)
    assert lower_again == Cores(240.0, 700.0)


def test_cores_asked_for_and_cores_used_of_a_minute_stand_each_at_its_highest() -> None:
    clock = Clock()
    modal = Modal({"fu-a": {FIRST: Cores(240.0, 60.0)}})
    cores = measured(modal, clock)
    asked_at(130.0, cores, clock)

    modal.cores = {"fu-a": {FIRST: Cores(120.0, 300.0)}}

    assert asked_at(140.0, cores, clock) == Cores(240.0, 300.0)


def test_minute_told_only_while_it_ran_is_not_given_until_an_answer_after_it_settled_is_no_lower() -> (
    None
):
    """Modal told the cores asked for before the cores used, and then nothing of the minute for a while."""
    clock = Clock()
    modal = Modal({"fu-a": {FIRST: Cores(120.0, 0.0)}})
    cores = measured(modal, clock)
    while_it_ran = asked_at(30.0, cores, clock)

    modal.cores = {"fu-a": {}}
    with_nothing = asked_at(130.0, cores, clock)
    modal.cores = {"fu-a": {FIRST: Cores(80.0, 0.0)}}
    with_less = asked_at(140.0, cores, clock)
    modal.cores = {"fu-a": {FIRST: Cores(240.0, 700.0)}}
    with_all_of_it = asked_at(150.0, cores, clock)

    assert (while_it_ran, with_nothing, with_less) == (Cores(), Cores(), Cores())
    assert with_all_of_it == Cores(240.0, 700.0)


def test_what_is_given_never_falls_from_one_answer_to_the_next() -> None:
    """Answers that rise, fall and come empty, minute by minute, over ten minutes."""
    clock = Clock()
    modal = Modal({"fu-a": {}})
    cores = measured(modal, clock)
    answers = [
        {FIRST: Cores(100.0, 0.0)},
        {FIRST: Cores(240.0, 500.0), SECOND: Cores(40.0, 0.0)},
        {},
        {FIRST: Cores(200.0, 480.0), SECOND: Cores(240.0, 20.0)},
        {FIRST: Cores(240.0, 520.0), SECOND: Cores(240.0, 900.0)},
        {SECOND: Cores(240.0, 880.0)},
        {FIRST: Cores(), SECOND: Cores()},
        {FIRST: Cores(240.0, 521.0), SECOND: Cores(240.0, 900.0)},
    ]

    given = []
    for place, answer in enumerate(answers * 3):
        modal.cores = {"fu-a": answer}
        given.append(asked_at(25.0 * (place + 1), cores, clock))

    assert all(
        later.asked_for >= sooner.asked_for and later.used >= sooner.used
        for sooner, later in pairwise(given)
    )
    assert given[0] == Cores()
    assert given[-1] == Cores(480.0, 1421.0)


def test_settled_minutes_of_every_function_of_the_job_are_asked_for_and_added() -> None:
    clock = Clock()
    modal = Modal(
        {
            "fu-in-regions": {FIRST: Cores(400.0, 100.0), SECOND: Cores(7.0, 7.0)},
            "fu-anywhere": {FIRST: Cores(80.0, 60.0)},
        }
    )
    cores = measured(modal, clock)

    given = asked_at(125.0, cores, clock, "fu-in-regions", "fu-anywhere")

    assert given == Cores(480.0, 160.0)
    assert [function for function, _, _ in modal.asked] == [
        "fu-in-regions",
        "fu-anywhere",
    ]


def test_modal_is_not_asked_while_the_job_has_made_no_function() -> None:
    clock, modal = Clock(), Modal({"fu-a": {LONG_AGO: Cores(40.0, 10.0)}})
    cores = measured(modal, clock)

    without_a_function = [cores.look([]), cores.look([])]
    clock.now = 3.0
    cores.look(["fu-a"])

    assert without_a_function == [None, None]
    assert modal.asked == [("fu-a", BEGAN, BEGAN + 3.0)]


def test_modal_is_asked_beside_the_thread_that_looks() -> None:
    clock, modal = Clock(), Modal({"fu-a": {LONG_AGO: Cores(40.0, 10.0)}})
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
    clock, modal = Clock(), Modal({"fu-a": {LONG_AGO: Cores(40.0, 10.0)}})
    put_off: list[Callable[[], object]] = []
    cores = measured(modal, clock, beside=put_off.append)

    cores.look(["fu-a"])
    put_off.pop()()
    clock.now = 10.0
    modal.cores = {"fu-a": {LONG_AGO: Cores(80.0, 30.0)}}
    cores.ask(["fu-a"])

    assert cores.look(["fu-a"]) == Cores(80.0, 30.0)
    assert cores.look(["fu-a"]) is None


def test_ask_that_fails_gives_no_answer_and_is_told_once_until_one_succeeds() -> None:
    clock, modal = Clock(), Modal(PermissionError("not for this function"))
    told: list[str] = []
    cores = measured(modal, clock, tell=told.append)

    answers = []
    for second in (0.0, 10.0, 20.0):
        clock.now = second
        answers.append(cores.look(["fu-a"]))
    modal.cores = {"fu-a": {LONG_AGO: Cores(40.0, 10.0)}}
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


def test_answer_for_one_function_is_not_taken_when_another_cannot_be_read() -> None:
    class OneFails(Modal):
        def __call__(
            self, function: str, since: float, until: float
        ) -> dict[Minute, Cores]:
            if function == "fu-anywhere":
                raise OSError("Modal did not answer")
            return {LONG_AGO: Cores(400.0, 100.0)}

    clock = Clock()
    cores = measured(OneFails({}), clock)

    cores.look(["fu-in-regions", "fu-anywhere"])
    clock.now = 10.0
    given = cores.look(["fu-in-regions"])

    assert given is None
    assert cores.look([]) == Cores(400.0, 100.0)
