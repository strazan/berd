import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from berd.backends import (
    chunk_calls,
    chunk_start,
    modal_app,
    modal_containers,
    second_try,
)
from berd.backends.modal_app import render_on_workers
from berd.backends.modal_regions import (
    LIST_CATCHES_UP_SECONDS,
    SECOND_TRY_SECONDS,
    WORKER_REGIONS,
)
from berd.backends.second_try import CallOut, ChunkOut, MoreWait, SecondTry
from berd.core.job import JobSpec
from berd.core.local_storage import LocalFolderStorage
from berd.worker.render_chunk import RenderError

SPEC = JobSpec(
    snapshot_id="launch-20261127",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
    chunk_size=2,
    max_workers=2,
)
GPU = "RTX-PRO-6000"
ROUNDS_AT_MOST = 20_000
IN_REGIONS = "fu-in-regions"
ANYWHERE = "fu-anywhere"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Listing:
    def __init__(self, listed: dict[str, set[str]] | Exception) -> None:
        self.listed = listed
        self.asked = 0

    def __call__(self) -> dict[str, set[str]]:
        self.asked += 1
        if isinstance(self.listed, Exception):
            raise self.listed
        return dict(self.listed)


def tried(listing: Listing, clock: Clock) -> SecondTry:
    return SecondTry(30.0, listing, clock)


def test_call_is_told_once_when_two_listings_name_no_container_for_it() -> None:
    clock, listing = Clock(), Listing({"fc-taken": {"ta-1"}})
    second = tried(listing, clock)
    second.went("fc-taken")
    second.went("fc-waits")

    clock.now = 29.9
    before = second.to_call_again()
    asked_before = listing.asked
    clock.now = 30.0
    after_one_listing = [second.to_call_again(), second.to_call_again()]
    asked_once = listing.asked
    clock.now = 38.0
    at_the_second = second.to_call_again()
    after = second.to_call_again()
    later = second.to_call_again()

    assert (before, asked_before) == ([], 0)
    assert (after_one_listing, asked_once) == ([[], []], 1)
    assert at_the_second == []
    assert after == ["fc-waits"]
    assert later == []
    assert listing.asked == 2


@pytest.mark.parametrize(
    ("second_listing_at", "told"),
    [(37.9, []), (38.0, ["fc-waits"])],
    ids=["sooner", "eight seconds after the first"],
)
def test_second_listing_counts_once_modals_list_has_caught_up_with_the_first(
    second_listing_at: float, told: list[str]
) -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    second.went("fc-waits")
    assert LIST_CATCHES_UP_SECONDS == 8

    clock.now = 30.0
    second.to_call_again()
    clock.now = second_listing_at
    second.to_call_again()

    assert second.to_call_again() == told
    assert listing.asked == 2


class WorkersCome:
    """Says when a new worker last came to the job, as the job process is told."""

    def __init__(self) -> None:
        self.last: float | None = None

    def __call__(self) -> float | None:
        return self.last


def told_at(second: SecondTry, clock: Clock, times: list[float]) -> dict[float, list]:
    told = {}
    for at in times:
        clock.now = at
        told[at] = second.to_call_again() + second.to_call_again()
    return told


def test_call_is_not_looked_for_while_workers_still_come_to_the_job() -> None:
    clock, listing, came = Clock(), Listing({}), WorkersCome()
    second = SecondTry(30.0, listing, clock, came=came)
    second.went("fc-waits")

    told = {}
    for at in range(10, 100, 10):
        came.last = at - 5.0
        told |= told_at(second, clock, [float(at)])

    assert told == {float(at): [] for at in range(10, 100, 10)}
    assert listing.asked == 0


def test_seconds_of_a_call_count_from_the_last_worker_that_came() -> None:
    clock, listing, came = Clock(), Listing({}), WorkersCome()
    second = SecondTry(30.0, listing, clock, came=came)
    second.went("fc-waits")
    came.last = 20.0

    told = told_at(second, clock, [30.0, 38.0, 49.9, 50.0, 58.0])

    assert told == {30.0: [], 38.0: [], 49.9: [], 50.0: [], 58.0: ["fc-waits"]}
    assert listing.asked == 2


def test_worker_that_came_before_a_call_was_made_does_not_make_it_wait_longer() -> None:
    clock, listing, came = Clock(), Listing({}), WorkersCome()
    second = SecondTry(30.0, listing, clock, came=came)
    came.last = 3.0
    clock.now = 100.0
    second.went("fc-waits")

    told = told_at(second, clock, [129.9, 130.0, 138.0])

    assert told == {129.9: [], 130.0: [], 138.0: ["fc-waits"]}


def test_listing_from_before_a_worker_came_counts_for_nothing() -> None:
    clock, listing, came = Clock(), Listing({}), WorkersCome()
    second = SecondTry(30.0, listing, clock, came=came)
    second.went("fc-waits")

    before = told_at(second, clock, [30.0])
    came.last = 33.0
    while_they_come = told_at(second, clock, [38.0, 46.0, 62.9])
    one_listing_after = told_at(second, clock, [63.0])
    two_listings_after = told_at(second, clock, [71.0])

    assert before == {30.0: []}
    assert while_they_come == {38.0: [], 46.0: [], 62.9: []}
    assert one_listing_after == {63.0: []}
    assert two_listings_after == {71.0: ["fc-waits"]}
    assert listing.asked == 3


def test_call_two_listings_found_is_not_told_when_a_worker_came_in_between() -> None:
    clock, listing, came = Clock(), Listing({}), WorkersCome()
    asked: list[Callable[[], object]] = []
    second = SecondTry(30.0, listing, clock, asked.append, came=came)
    second.went("fc-waits")

    clock.now = 30.0
    second.to_call_again()
    asked.pop()()
    clock.now = 38.0
    second.to_call_again()
    asked.pop()()
    came.last = 38.5
    told = told_at(second, clock, [39.0, 60.0, 68.4])
    for at in (68.5, 76.5):
        clock.now = at
        second.to_call_again()
        asked.pop()()
    clock.now = 77.0

    assert told == {39.0: [], 60.0: [], 68.4: []}
    assert second.to_call_again() == ["fc-waits"]


def test_call_that_waits_again_is_told_after_its_seconds_and_two_listings_once_more() -> (
    None
):
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    second.went("fc-waits")
    first = told_at(second, clock, [30.0, 38.0])

    clock.now = 39.0
    second.waits_again("fc-waits")
    again = told_at(second, clock, [47.0, 68.9, 69.0, 77.0])

    assert first == {30.0: [], 38.0: ["fc-waits"]}
    assert again == {47.0: [], 68.9: [], 69.0: [], 77.0: ["fc-waits"]}


def test_call_a_later_listing_names_a_container_for_is_never_told() -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    second.went("fc-taken-late")

    clock.now = 30.0
    found = [second.to_call_again()]
    listing.listed = {"fc-taken-late": {"ta-1"}}
    clock.now = 34.0
    found += [second.to_call_again(), second.to_call_again()]
    listing.listed = {}
    for later in (38.0, 46.0, 400.0):
        clock.now = later
        found += [second.to_call_again(), second.to_call_again()]

    assert found == [[]] * 9
    assert listing.asked == 2


def test_calls_no_container_took_are_told_in_the_order_they_were_made() -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    for call_id in ("fc-3", "fc-1", "fc-2"):
        clock.now += 0.1
        second.went(call_id)

    clock.now = 31.0
    second.to_call_again()
    clock.now = 39.0
    second.to_call_again()

    assert second.to_call_again() == ["fc-3", "fc-1", "fc-2"]


def test_call_that_a_container_took_is_not_looked_for_again() -> None:
    clock, listing = Clock(), Listing({"fc-taken": {"ta-1"}})
    second = tried(listing, clock)
    second.went("fc-taken")

    clock.now = 40.0
    first = [second.to_call_again(), second.to_call_again()]
    clock.now = 400.0
    later = [second.to_call_again(), second.to_call_again()]

    assert first + later == [[], [], [], []]
    assert listing.asked == 1


def test_call_that_modal_lists_with_no_container_counts_as_not_taken() -> None:
    clock, listing = Clock(), Listing({"fc-waits": set()})
    second = tried(listing, clock)
    second.went("fc-waits")

    clock.now = 31.0
    second.to_call_again()
    clock.now = 39.0
    second.to_call_again()

    assert second.to_call_again() == ["fc-waits"]


def test_call_that_has_ended_is_not_told_although_the_listings_found_it() -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    second.went("fc-ends")
    second.went("fc-waits")

    clock.now = 31.0
    second.to_call_again()
    clock.now = 39.0
    second.to_call_again()
    second.ended("fc-ends")

    assert second.to_call_again() == ["fc-waits"]


def test_call_that_ended_between_the_two_listings_is_not_told() -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    second.went("fc-ends")

    clock.now = 31.0
    second.to_call_again()
    second.ended("fc-ends")
    clock.now = 39.0
    found = [second.to_call_again(), second.to_call_again()]

    assert found == [[], []]
    assert listing.asked == 1


def test_listing_that_fails_is_no_listing_and_is_asked_again() -> None:
    clock, listing = Clock(), Listing(ConnectionError("no answer"))
    second = tried(listing, clock)
    second.went("fc-waits")

    clock.now = 31.0
    found = [second.to_call_again(), second.to_call_again()]
    clock.now = 39.0
    found += [second.to_call_again(), second.to_call_again()]
    listing.listed = {}
    clock.now = 41.0
    found += [second.to_call_again(), second.to_call_again()]
    clock.now = 48.9
    found += [second.to_call_again(), second.to_call_again()]
    clock.now = 51.0
    found += [second.to_call_again(), second.to_call_again()]

    assert found == [[]] * 9 + [["fc-waits"]]
    assert listing.asked == 5


def test_modal_is_asked_no_more_often_than_every_two_seconds() -> None:
    clock, listing = Clock(), Listing({})
    second = tried(listing, clock)
    second.went("fc-first")
    clock.now = 1.0
    second.went("fc-second")
    assert second_try.LOOK_SECONDS == 2

    clock.now = 30.0
    second.to_call_again()
    clock.now = 31.9
    second.to_call_again()
    asked_within_two_seconds = listing.asked
    clock.now = 32.0
    second.to_call_again()
    asked_after_two_seconds = listing.asked
    clock.now = 38.0
    second.to_call_again()
    found_first = second.to_call_again()
    clock.now = 40.0
    second.to_call_again()

    assert (asked_within_two_seconds, asked_after_two_seconds) == (1, 2)
    assert found_first == ["fc-first"]
    assert second.to_call_again() == ["fc-second"]
    assert listing.asked == 4


def test_listing_runs_beside_and_counts_from_when_it_was_asked() -> None:
    clock, listing = Clock(), Listing({})
    put_off: list[Callable[[], object]] = []
    second = SecondTry(30.0, listing, clock, put_off.append)
    second.went("fc-waits")

    clock.now = 30.0
    while_it_runs = [second.to_call_again(), second.to_call_again()]
    asked_while_it_runs = listing.asked
    clock.now = 35.0
    put_off.pop()()
    clock.now = 38.0
    while_the_second_runs = second.to_call_again()
    put_off.pop()()

    assert (while_it_runs, asked_while_it_runs) == ([[], []], 0)
    assert while_the_second_runs == []
    assert second.to_call_again() == ["fc-waits"]


def sooner_tried(listing: Listing, clock: Clock) -> SecondTry:
    return SecondTry(60.0, listing, clock, sooner=20.0)


def found_at(
    second: SecondTry, clock: Clock, until: float, each: Callable[[float], object] = id
) -> dict[str, float]:
    """When each call was told, with a round every half second, as the job process has them."""
    found: dict[str, float] = {}
    while clock.now <= until:
        each(clock.now)
        for call_id in second.to_call_again():
            found[call_id] = clock.now
        clock.now += 0.5
    return found


def test_call_waits_twenty_seconds_where_more_calls_wait_than_containers_came() -> None:
    clock, listing = Clock(), Listing({"fc-taken": {"ta-1"}})
    second = sooner_tried(listing, clock)
    for call_id in ("fc-taken", "fc-waits", "fc-waits-too"):
        second.went(call_id)

    found = found_at(second, clock, until=30.0)

    assert found == {"fc-waits": 20.0, "fc-waits-too": 20.0}


@pytest.mark.parametrize(
    "taken",
    [
        {"fc-a": {"ta-1"}, "fc-b": {"ta-2"}},
        {"fc-a": {"ta-1"}, "fc-b": {"ta-2"}, "fc-c": {"ta-3"}},
    ],
    ids=["as many came as wait", "more came than wait"],
)
def test_call_waits_its_minute_and_two_listings_where_as_many_containers_came_as_calls_wait(
    taken: dict[str, set[str]],
) -> None:
    clock, listing = Clock(), Listing(taken)
    second = sooner_tried(listing, clock)
    for call_id in (*taken, "fc-waits", "fc-waits-too"):
        second.went(call_id)

    found = found_at(second, clock, until=80.0)

    assert found.keys() == {"fc-waits", "fc-waits-too"}
    assert all(68.0 <= at < 68.0 + 2 * second_try.LOOK_SECONDS for at in found.values())


def test_one_call_that_waits_alone_waits_twenty_seconds() -> None:
    clock, listing = Clock(), Listing({})
    second = sooner_tried(listing, clock)
    second.went("fc-the-only-one")

    assert found_at(second, clock, until=30.0) == {"fc-the-only-one": 20.0}


def test_container_that_took_several_calls_has_come_once() -> None:
    clock = Clock()
    listing = Listing({"fc-first": {"ta-1"}, "fc-next": {"ta-1"}})
    second = sooner_tried(listing, clock)
    for call_id in ("fc-first", "fc-next", "fc-waits", "fc-waits-too"):
        second.went(call_id)

    found = found_at(second, clock, until=30.0)

    assert found == {"fc-waits": 20.0, "fc-waits-too": 20.0}


def test_calls_that_wait_and_containers_that_came_are_counted_for_each_way() -> None:
    clock = Clock()
    listing = Listing({"fc-a": {"ta-1"}, "fc-b": {"ta-2"}})
    second = sooner_tried(listing, clock)
    for call_id in ("fc-a", "fc-b", "fc-waits-for-the-first"):
        second.went(call_id, 0)
    second.went("fc-waits-for-the-second", 1)

    found = found_at(second, clock, until=80.0)

    assert found["fc-waits-for-the-second"] == 20.0
    assert found["fc-waits-for-the-first"] >= 68.0


def test_calls_of_a_later_way_wait_their_minute_where_enough_containers_of_that_way_came() -> (
    None
):
    clock = Clock()
    listing = Listing({"fc-second-a": {"ta-1"}, "fc-second-b": {"ta-2"}})
    second = sooner_tried(listing, clock)
    second.went("fc-waits-for-the-first", 0)
    for call_id in ("fc-second-a", "fc-second-b", "fc-waits-for-the-second"):
        second.went(call_id, 1)

    found = found_at(second, clock, until=80.0)

    assert found["fc-waits-for-the-first"] == 20.0
    assert found["fc-waits-for-the-second"] >= 68.0


def test_calls_modal_lists_that_were_never_told_count_for_nothing() -> None:
    clock = Clock()
    of_another_job = {f"fc-of-another-job-{n}": {f"ta-{n}"} for n in range(5)}
    second = sooner_tried(Listing(of_another_job), clock)
    second.went("fc-waits")

    assert found_at(second, clock, until=30.0) == {"fc-waits": 20.0}


def test_call_that_has_ended_waits_no_more_and_has_not_come() -> None:
    clock, listing = Clock(), Listing({"fc-taken": {"ta-1"}})
    second = sooner_tried(listing, clock)
    for call_id in ("fc-taken", "fc-waits", "fc-withdrawn"):
        second.went(call_id)
    second.ended("fc-withdrawn")

    found = found_at(second, clock, until=80.0)

    assert found.keys() == {"fc-waits"}
    assert found["fc-waits"] >= 68.0


def test_listings_for_the_twenty_seconds_begin_ten_seconds_after_the_call() -> None:
    clock, listing = Clock(), Listing({})
    second = sooner_tried(listing, clock)
    second.went("fc-waits")
    asked: dict[float, int] = {}

    found_at(second, clock, 20.0, lambda at: asked.setdefault(at, listing.asked))

    assert LIST_CATCHES_UP_SECONDS + second_try.LOOK_SECONDS == 10
    assert (asked[10.0], asked[10.5], asked[12.5]) == (0, 1, 2)
    assert listing.asked == 5


def test_call_is_found_sooner_only_by_two_listings_eight_seconds_apart() -> None:
    clock, listing = Clock(), Listing(OSError("Modal did not answer"))
    second = sooner_tried(listing, clock)
    second.went("fc-waits")

    def modal_answers_from_fifteen_seconds_on(at: float) -> None:
        if at >= 15.0:
            listing.listed = {}

    found = found_at(second, clock, 40.0, modal_answers_from_fifteen_seconds_on)

    assert 23.0 <= found["fc-waits"] < 23.0 + 2 * second_try.LOOK_SECONDS


def test_call_is_not_found_sooner_or_later_while_modal_gives_no_listing() -> None:
    clock, listing = Clock(), Listing(OSError("Modal did not answer"))
    second = sooner_tried(listing, clock)
    second.went("fc-waits")

    assert found_at(second, clock, until=90.0) == {}
    assert listing.asked > 30


def test_call_waits_its_minute_once_enough_containers_have_come() -> None:
    clock, listing = Clock(), Listing({})
    second = sooner_tried(listing, clock)
    second.went("fc-taken-after-fifteen-seconds")
    second.went("fc-waits")

    def a_container_comes(at: float) -> None:
        if at >= 15.0:
            listing.listed = {"fc-taken-after-fifteen-seconds": {"ta-1"}}

    found = found_at(second, clock, 80.0, a_container_comes)

    assert found.keys() == {"fc-waits"}
    assert 68.0 <= found["fc-waits"] < 68.0 + 2 * second_try.LOOK_SECONDS


def test_call_that_is_made_later_waits_its_minute_where_more_containers_came_before() -> (
    None
):
    clock = Clock()
    listing = Listing({"fc-a": {"ta-1"}, "fc-b": {"ta-2"}})
    second = sooner_tried(listing, clock)
    second.went("fc-a")
    second.went("fc-b")
    found_at(second, clock, until=100.0)
    made_at = clock.now
    second.went("fc-of-a-later-chunk")

    found = found_at(second, clock, until=made_at + 80.0)

    assert found.keys() == {"fc-of-a-later-chunk"}
    assert found["fc-of-a-later-chunk"] - made_at >= 68.0


def test_call_found_after_twenty_seconds_tells_once_how_many_waited_and_came() -> None:
    clock = Clock()
    listing = Listing({"fc-a": {"ta-1"}, "fc-b": {"ta-2"}})
    second = sooner_tried(listing, clock)
    for call_id in ("fc-a", "fc-b", "fc-waits"):
        second.went(call_id, 0)
    second.went("fc-waits-for-the-second", 1)

    found_at(second, clock, until=80.0)

    assert second.waited_sooner("fc-waits-for-the-second") == MoreWait(1, 0)
    assert second.waited_sooner("fc-waits-for-the-second") is None
    assert second.waited_sooner("fc-waits") is None


def test_call_waits_its_seconds_however_many_wait_where_no_sooner_wait_is_set() -> None:
    clock, listing = Clock(), Listing({})
    second = SecondTry(60.0, listing, clock)
    second.went("fc-waits")
    second.went("fc-waits-too")
    asked: dict[float, int] = {}

    found = found_at(
        second, clock, 80.0, lambda at: asked.setdefault(at, listing.asked)
    )

    assert asked[60.0] == 0
    assert found == {"fc-waits": 68.5, "fc-waits-too": 68.5}


class Call:
    def __init__(self, result: object) -> None:
        self.result = result
        self.cancelled = 0
        self.asked = 0

    def get(self, timeout: float) -> object:
        self.asked += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def cancel(self) -> None:
        self.cancelled += 1


def test_chunk_that_is_out_passes_on_its_result_and_tells_its_end_once_it_has_one() -> (
    None
):
    ended: list[CallOut] = []
    waits, done = Call(TimeoutError()), Call([1, 2])
    first, again = CallOut("fc-1", 0, waits), CallOut("fc-2", 1, done)
    out = ChunkOut([first], ended.append)

    with pytest.raises(TimeoutError):
        out.get(timeout=0)
    still_out = list(ended)
    out.calls = [again]

    assert out.get(timeout=0) == [1, 2]
    assert (still_out, ended) == ([], [again])
    out.cancel()
    assert (waits.cancelled, done.cancelled) == (0, 1)


def test_chunk_that_is_asked_whether_it_has_ended_keeps_its_result_for_the_round() -> (
    None
):
    ended: list[CallOut] = []
    waits, done = Call(TimeoutError()), Call([1, 2])
    again = CallOut("fc-2", 1, done)
    out = ChunkOut([CallOut("fc-1", 0, waits)], ended.append)

    still_out = out.has_ended()
    out.calls = [again]
    has_ended = [out.has_ended(), out.has_ended()]
    told_before_the_round = list(ended)

    assert (still_out, has_ended) == (False, [True, True])
    assert out.get(timeout=0) == [1, 2]
    assert (waits.asked, done.asked) == (1, 1)
    assert (told_before_the_round, ended) == ([], [again])


def test_chunk_that_failed_has_ended_and_gives_its_failure_to_the_round() -> None:
    ended: list[CallOut] = []
    failure = RenderError("no scene")
    failed = Call(failure)
    out = ChunkOut([CallOut("fc-1", 0, failed)], ended.append)

    assert out.has_ended()
    with pytest.raises(RenderError) as raised:
        out.get(timeout=0)
    assert raised.value is failure
    assert (failed.asked, ended) == (1, [])


def test_chunk_out_with_two_calls_has_ended_when_one_gives_its_result_and_tells_which() -> (
    None
):
    ended: list[CallOut] = []
    waits, done = Call(TimeoutError()), Call([1, 2])
    first, beside = CallOut("fc-1", 0, waits), CallOut("fc-2", 1, done)
    out = ChunkOut([first, beside], ended.append)

    assert out.has_ended()
    assert out.get(timeout=0) == [1, 2]
    assert ended == [beside]
    assert (waits.asked, done.asked) == (1, 1)


def test_chunk_out_with_two_calls_that_both_have_a_result_takes_the_one_that_went_out_first() -> (
    None
):
    ended: list[CallOut] = []
    sooner, later = Call(["of the first"]), Call(["of the second"])
    first, beside = CallOut("fc-1", 0, sooner), CallOut("fc-2", 1, later)
    out = ChunkOut([first, beside], ended.append)

    assert out.get(timeout=0) == ["of the first"]
    assert ended == [first]
    assert later.asked == 0


def test_chunk_out_with_two_calls_that_have_no_result_is_still_out() -> None:
    ended: list[CallOut] = []
    calls = [Call(TimeoutError()), Call(TimeoutError())]
    out = ChunkOut(
        [CallOut(f"fc-{at}", at, call) for at, call in enumerate(calls)], ended.append
    )

    assert not out.has_ended()
    with pytest.raises(TimeoutError):
        out.get(timeout=0)
    assert ended == []
    assert [call.asked for call in calls] == [2, 2]


def test_call_that_failed_leaves_its_chunk_to_the_other_calls_and_is_told_once() -> (
    None
):
    ended: list[CallOut] = []
    left: list[tuple[CallOut, Exception]] = []
    failure = RenderError("the card ran out of memory")
    waits, failed, beside = Call(TimeoutError()), Call(failure), Call(TimeoutError())
    first, second, third = (
        CallOut(f"fc-{at}", at, call) for at, call in enumerate((waits, failed, beside))
    )
    out = ChunkOut(
        [first, second, third], ended.append, lambda *told: left.append(told)
    )

    for _ in range(3):
        with pytest.raises(TimeoutError):
            out.get(timeout=0)
    still_out = out.has_ended()

    assert not still_out
    assert out.calls == [first, third]
    assert left == [(second, failure)]
    assert out.gone == [(second, failure)]
    assert ended == []
    assert (waits.cancelled, failed.cancelled, beside.cancelled) == (0, 0, 0)
    assert (waits.asked, failed.asked, beside.asked) == (4, 1, 4)


def test_chunk_whose_call_failed_ends_with_the_result_of_another_of_its_calls() -> None:
    ended: list[CallOut] = []
    failed, done = Call(RenderError("the card ran out of memory")), Call([1, 2])
    first, beside = CallOut("fc-1", 0, failed), CallOut("fc-2", 1, done)
    out = ChunkOut([first, beside], ended.append)

    assert out.has_ended()
    assert out.get(timeout=0) == [1, 2]
    assert ended == [beside]
    assert out.calls == [beside]


def test_chunk_fails_when_the_last_of_its_calls_has_failed_and_not_before() -> None:
    left: list[tuple[CallOut, Exception]] = []
    of_the_first, of_the_last = RenderError("out of memory"), RenderError("no scene")
    failed, later = Call(of_the_first), Call(TimeoutError())
    first, beside = CallOut("fc-1", 1, failed), CallOut("fc-2", 0, later)
    out = ChunkOut([first, beside], lambda call: None, lambda *told: left.append(told))

    with pytest.raises(TimeoutError):
        out.get(timeout=0)
    later.result = of_the_last
    with pytest.raises(RenderError) as raised:
        out.get(timeout=0)

    assert raised.value is of_the_last
    assert left == [(first, of_the_first)]
    assert out.gone == [(first, of_the_first), (beside, of_the_last)]
    assert out.calls == [beside]


def test_failure_of_a_chunk_whose_calls_all_failed_is_made_of_each_call_and_its_failure() -> (
    None
):
    made_of: list[list[tuple[CallOut, Exception]]] = []
    of_both = ValueError("both failed")
    of_the_first, of_the_last = RenderError("out of memory"), RenderError("no scene")
    first = CallOut("fc-1", 1, Call(of_the_first))
    beside = CallOut("fc-2", 0, Call(of_the_last))

    def failure_of(gone: list[tuple[CallOut, Exception]]) -> Exception:
        made_of.append(list(gone))
        return of_both

    out = ChunkOut([first, beside], lambda call: None, failure_of=failure_of)

    assert out.has_ended()
    with pytest.raises(ValueError, match="both failed") as raised:
        out.get(timeout=0)

    assert raised.value is of_both
    assert raised.value.__cause__ is of_the_last
    assert made_of == [[(first, of_the_first), (beside, of_the_last)]]


def test_chunk_with_one_call_that_failed_tells_of_no_call_it_is_left_to() -> None:
    left: list[tuple[CallOut, Exception]] = []
    failure = RenderError("no scene")
    only = CallOut("fc-1", 0, Call(failure))
    out = ChunkOut([only], lambda call: None, lambda *told: left.append(told))

    with pytest.raises(RenderError) as raised:
        out.get(timeout=0)

    assert raised.value is failure
    assert raised.value.__cause__ is None
    assert left == []
    assert out.calls == [only]


def test_cancel_of_a_chunk_cancels_every_call_it_is_out_with_though_one_cannot_be() -> (
    None
):
    class CannotBeCancelled(Call):
        def cancel(self) -> None:
            super().cancel()
            raise ConnectionError("Modal did not answer")

    refuses, waits = CannotBeCancelled(TimeoutError()), Call(TimeoutError())
    out = ChunkOut(
        [CallOut("fc-1", 0, refuses), CallOut("fc-2", 1, waits)], lambda call: None
    )

    out.cancel()

    assert (refuses.cancelled, waits.cancelled) == (1, 1)


class CallOfAChunk:
    def __init__(self, worker: "WorkersInRegionsAndOut", start: int, on: str) -> None:
        self.worker = worker
        self.start = start
        self.on = on
        self.object_id = f"fc-{len(worker.calls) + 1}"
        self.went = worker.clock.now
        self.rounds_left = worker.rounds
        self.cancelled = False

    @property
    def taken(self) -> bool:
        return self.taken_for() >= 0

    @property
    def listed(self) -> bool:
        return self.taken_for() >= self.worker.list_is_behind

    def taken_for(self) -> float:
        waited = self.worker.clock.now - self.went
        if self.on == ANYWHERE:
            return waited - self.worker.taken_anywhere_after
        return waited - self.worker.taken_in_regions_after(self.start)

    def get(self, timeout: float) -> object:
        self.worker.asked += 1
        assert self.worker.asked < ROUNDS_AT_MOST, "The job does not end"
        if self is self.worker.running()[0]:
            self.worker.clock.now += self.worker.seconds_a_round
        if not self.taken or self.rounds_left:
            self.rounds_left -= 1 if self.taken else 0
            raise TimeoutError
        self.worker.done.append(self)
        return [self.start, self.start + 1]

    def cancel(self) -> None:
        self.cancelled = True


class Variant:
    def __init__(self, worker: "WorkersInRegionsAndOut", options: dict) -> None:
        self.worker = worker
        self.options = options
        self.object_id = IN_REGIONS if options.get("region") else ANYWHERE

    def spawn(self, *arguments: Any, **more: Any) -> CallOfAChunk:
        call = CallOfAChunk(self.worker, arguments[2], self.object_id)
        self.worker.calls.append(call)
        return call


class WorkersInRegionsAndOut:
    """A worker function of which a call in regions is taken after some seconds, or never.

    Modal's list names the container of a call `list_is_behind` seconds after
    the container took it.
    """

    object_id = ANYWHERE

    def __init__(
        self,
        clock: Clock,
        taken_in_regions_after: Callable[[int], float],
        rounds: int = 2,
        seconds_a_round: float = 1.0,
        listing: Exception | None = None,
        taken_anywhere_after: float = 0.0,
        list_is_behind: float = 0.0,
    ) -> None:
        self.clock = clock
        self.list_is_behind = list_is_behind
        self.taken_anywhere_after = taken_anywhere_after
        self.taken_in_regions_after = taken_in_regions_after
        self.rounds = rounds
        self.seconds_a_round = seconds_a_round
        self.listing = listing
        self.calls: list[CallOfAChunk] = []
        self.done: list[CallOfAChunk] = []
        self.asked = 0
        self.asked_for: list[dict] = []
        self.asked_of_modal: list[str] = []

    def with_options(self, **options: Any) -> Variant:
        self.asked_for.append(options)
        return Variant(self, options)

    def spawn(self, *arguments: Any, **more: Any) -> CallOfAChunk:
        return Variant(self, {}).spawn(*arguments, **more)

    def running(self) -> list[CallOfAChunk]:
        return [
            call for call in self.calls if call not in self.done and not call.cancelled
        ]

    def listed(self, function_id: str, calls: int) -> dict[str, set[str]]:
        self.asked_of_modal.append(function_id)
        if self.listing:
            raise self.listing
        return {
            call.object_id: {f"ta-of-{call.object_id}"}
            for call in self.calls
            if call.on == function_id and call.listed
        }

    def went(self, on: str) -> list[int]:
        return [call.start for call in self.calls if call.on == on]


NEVER = float("inf")


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "storage")


@pytest.fixture(autouse=True)
def rounds_without_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunk_calls, "POLL_SECONDS", 0)
    monkeypatch.setattr(modal_containers, "LOOK_SECONDS", 0)
    monkeypatch.setattr(chunk_start, "LOOK_SECONDS", 0)


def rendered(
    storage: LocalFolderStorage,
    worker: WorkersInRegionsAndOut,
    spec: JobSpec = SPEC,
    gpu: str | None = None,
    **settings: Any,
) -> tuple[list[object], list[str]]:
    stopped: list[str] = []
    results = render_on_workers(
        storage,
        "job-a",
        gpu,
        spec,
        spec.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        containers_listed=worker.listed,
        stop_worker=stopped.append,
        **settings,
    )
    return results, stopped


def lines_of(written: str) -> list[str]:
    start = re.compile(r"\S+ berd job job-a: ")
    return [start.sub("", line) for line in written.splitlines() if start.match(line)]


def test_workers_of_a_job_without_a_gpu_are_asked_for_in_the_us_and_europe(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: 3.0)

    results, _ = rendered(storage, worker)

    assert WORKER_REGIONS == ("us", "eu")
    assert results == [[1, 2], [3, 4]]
    assert worker.asked_for == [{"gpu": None, "volumes": {}, "region": ["us", "eu"]}]
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == []


def test_workers_of_a_job_with_a_gpu_are_asked_for_in_no_region_and_called_once(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER, taken_anywhere_after=90.0
    )

    results, _ = rendered(storage, worker, gpu=GPU)

    assert results == [[1, 2], [3, 4]]
    assert worker.clock.now >= 90
    assert worker.asked_for == [{"gpu": GPU, "volumes": {}}]
    assert worker.went(ANYWHERE) == [1, 3]
    assert [call for call in worker.calls if call.cancelled] == []


def test_chunk_no_worker_took_in_its_regions_is_called_again_with_no_region(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER if start == 3 else 2.0, rounds=60
    )

    results, stopped = rendered(storage, worker)

    first, waited, again = worker.calls
    assert SECOND_TRY_SECONDS == 30
    assert results == [[1, 2], [3, 4]]
    assert [(call.start, call.on) for call in worker.calls] == [
        (1, IN_REGIONS),
        (3, IN_REGIONS),
        (3, ANYWHERE),
    ]
    assert (first.cancelled, waited.cancelled, again.cancelled) == (False, True, False)
    confirmed_after = 30 + LIST_CATCHES_UP_SECONDS
    assert 0 <= again.went - waited.went - confirmed_after < 2 * second_try.LOOK_SECONDS
    assert worker.asked_for == [{"gpu": None, "volumes": {}, "region": ["us", "eu"]}]
    assert sorted(stopped) == ["ta-of-fc-1", "ta-of-fc-3"]
    told = lines_of(capsys.readouterr().out)
    said = (
        "frames 3 to 4: no worker took the chunk within 30 seconds in us or eu, "
        "so it is called again with no region"
    )
    assert told.count(said) == 1
    assert told[told.index(said) + 1 :][:2] == [
        "frames 3 to 4: the job process starts the call of the chunk",
        "frames 3 to 4: the call of the chunk is started, fc-3",
    ]


def test_chunks_of_a_job_without_a_gpu_wait_their_seconds_in_the_regions_however_many_wait(
    storage: LocalFolderStorage, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both chunks wait and no worker has come: the wait is the one of the regions, as before."""
    worker = WorkersInRegionsAndOut(Clock(), lambda start: NEVER, rounds=5)

    results, _ = rendered(storage, worker)

    in_regions = [call for call in worker.calls if call.on == IN_REGIONS]
    anywhere = [call for call in worker.calls if call.on == ANYWHERE]
    assert results == [[1, 2], [3, 4]]
    assert [call.start for call in anywhere] == [1, 3]
    confirmed_after = SECOND_TRY_SECONDS + LIST_CATCHES_UP_SECONDS
    for waited, again in zip(in_regions, anywhere, strict=True):
        after = again.went - waited.went - confirmed_after
        assert 0 <= after < 2 * second_try.LOOK_SECONDS
        assert waited.cancelled
    told = lines_of(capsys.readouterr().out)
    assert not any("chunks wait for a worker" in line for line in told)
    assert sum("within 30 seconds in us or eu" in line for line in told) == 2


def test_workers_a_chunk_is_called_again_on_have_room_for_it_and_are_capped_when_a_chunk_ends(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(modal_app, "volume_to_hand_on", lambda storage: "the Volume")
    clock = Clock()
    worker = WorkersInRegionsAndOut(
        clock, lambda start: NEVER if start == 3 else 2.0, rounds=60
    )
    caps: list[tuple[str, int, float]] = []

    rendered(
        storage,
        worker,
        set_cap=lambda function, containers: caps.append(
            (function.object_id, containers, clock.now)
        ),
    )

    again = worker.calls[2]
    assert (again.start, again.on) == (3, ANYWHERE)
    assert SPEC.max_workers == 2
    in_the_regions, anywhere = caps
    assert in_the_regions == (IN_REGIONS, 1, pytest.approx(again.went, abs=1.5))
    assert anywhere[:2] == (ANYWHERE, 1)
    assert anywhere[2] > again.went + 10


def test_chunk_that_is_called_again_with_no_region_asks_for_the_memory_of_its_frames(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER if start == 3 else 2.0, rounds=60
    )

    rendered(storage, worker, frame_size=lambda: (4096, 3072))

    assert worker.asked_for == [
        {"gpu": None, "volumes": {}, "region": ["us", "eu"], "memory": 12396},
        {"gpu": None, "volumes": {}, "memory": 12396},
    ]
    assert [(call.start, call.on) for call in worker.calls] == [
        (1, IN_REGIONS),
        (3, IN_REGIONS),
        (3, ANYWHERE),
    ]


def test_way_no_chunk_went_on_to_is_never_asked_of_modal(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: 2.0, rounds=60)

    results, _ = rendered(storage, worker, frame_size=lambda: (4096, 3072))

    assert results == [[1, 2], [3, 4]]
    assert worker.asked_for == [
        {"gpu": None, "volumes": {}, "region": ["us", "eu"], "memory": 12396}
    ]
    assert set(worker.asked_of_modal) == {IN_REGIONS}


def test_second_try_asks_modal_about_the_calls_that_can_be_made_again_and_no_others(
    storage: LocalFolderStorage,
) -> None:
    four_chunks = replace(SPEC, frame_end=8)
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: 2.0 if start == 3 else NEVER, rounds=8
    )
    asked: list[tuple[str, bool, bool]] = []

    def listed(function_id: str, calls: int) -> dict[str, set[str]]:
        went = worker.calls
        every_chunk_is_out = {call.start for call in went} == {1, 3, 5, 7}
        with_no_region_by_now = any(call.on == ANYWHERE for call in went)
        asked.append((function_id, with_no_region_by_now, every_chunk_is_out))
        return worker.listed(function_id, calls)

    results = render_on_workers(
        storage,
        "job-a",
        None,
        four_chunks,
        four_chunks.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        containers_listed=listed,
        stop_worker=lambda container: None,
    )

    assert results == [[1, 2], [3, 4], [5, 6], [7, 8]]
    while_a_chunk_waited_in_regions = [
        function
        for function, with_no_region_by_now, every_chunk_is_out in asked
        if with_no_region_by_now and not every_chunk_is_out
    ]
    assert len(while_a_chunk_waited_in_regions) > 1
    assert set(while_a_chunk_waited_in_regions) == {IN_REGIONS}


def test_free_container_is_stopped_while_a_chunk_of_the_second_try_still_renders(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER if start == 3 else 2.0, rounds=60
    )
    still_rendering: dict[str, int] = {}

    def stop(container: str) -> None:
        still_rendering[container] = len(worker.running())

    render_on_workers(
        storage,
        "job-a",
        None,
        SPEC,
        SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        containers_listed=worker.listed,
        stop_worker=stop,
    )

    assert still_rendering == {"ta-of-fc-1": 1, "ta-of-fc-3": 0}


def test_chunk_a_worker_took_is_not_called_again_however_long_it_renders(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: 29.0, rounds=500)

    results, _ = rendered(storage, worker)

    assert results == [[1, 2], [3, 4]]
    assert worker.clock.now > 500
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == []
    assert [call for call in worker.calls if call.cancelled] == []


@pytest.mark.parametrize("taken_after", [22.0, 28.0, 30.0], ids=["22", "28", "30"])
def test_chunk_a_worker_took_late_is_not_called_again_while_modals_list_is_behind(
    storage: LocalFolderStorage,
    capsys: pytest.CaptureFixture[str],
    taken_after: float,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(),
        lambda start: taken_after if start == 3 else 2.0,
        rounds=60,
        list_is_behind=6.0,
    )

    results, stopped = rendered(storage, worker)

    assert results == [[1, 2], [3, 4]]
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == []
    assert [call for call in worker.calls if call.cancelled] == []
    assert sorted(stopped) == ["ta-of-fc-1", "ta-of-fc-2"]
    assert "no worker took the chunk" not in capsys.readouterr().out


def test_container_of_a_chunk_a_worker_took_late_is_stopped_only_when_the_chunk_is_done(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(),
        lambda start: 28.0 if start == 3 else 2.0,
        rounds=60,
        list_is_behind=6.0,
    )
    done_at_the_stop: dict[str, list[str]] = {}

    def stop(container: str) -> None:
        done_at_the_stop[container] = [call.object_id for call in worker.done]

    render_on_workers(
        storage,
        "job-a",
        None,
        SPEC,
        SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
        containers_listed=worker.listed,
        stop_worker=stop,
    )

    assert done_at_the_stop == {
        "ta-of-fc-1": ["fc-1"],
        "ta-of-fc-2": ["fc-1", "fc-2"],
    }


class CallWhoseResultComesAfterItWasAsked:
    object_id = "fc-1"

    def __init__(self, worker: "ListsNoContainer") -> None:
        self.worker = worker
        self.has_result = False
        self.cancelled = False

    def get(self, timeout: float) -> object:
        asked_at = self.worker.clock.now
        self.worker.clock.now += 1.0
        assert asked_at < ROUNDS_AT_MOST, "The job does not end"
        if self.has_result:
            return [1, 2]
        self.has_result = asked_at >= self.worker.result_after
        raise TimeoutError

    def cancel(self) -> None:
        self.cancelled = True


class ListsNoContainer:
    """A worker function for whose one call Modal's list never names a container.

    The call is asked for its result once a second. It has one right after it
    was asked at `result_after` seconds, so the next round finds it there.
    """

    object_id = ANYWHERE

    def __init__(self, clock: Clock, result_after: float) -> None:
        self.clock = clock
        self.result_after = result_after
        self.listed_at: list[float] = []
        self.calls: list[CallWhoseResultComesAfterItWasAsked] = []

    def with_options(self, **options: Any) -> "ListsNoContainer":
        return self

    def spawn(self, *arguments: Any, **more: Any) -> object:
        self.calls.append(CallWhoseResultComesAfterItWasAsked(self))
        return self.calls[-1]

    def listed(self, function_id: str, calls: int) -> dict[str, set[str]]:
        self.listed_at.append(self.clock.now)
        return {}


@pytest.mark.parametrize(
    "result_after",
    [SECOND_TRY_SECONDS, SECOND_TRY_SECONDS + LIST_CATCHES_UP_SECONDS],
    ids=["as the first listing names none", "as the second names none"],
)
def test_chunk_whose_result_is_there_is_not_called_again_whatever_modal_lists(
    storage: LocalFolderStorage,
    capsys: pytest.CaptureFixture[str],
    result_after: float,
) -> None:
    one_chunk = replace(SPEC, frame_end=2)
    worker = ListsNoContainer(Clock(), result_after)

    results, _ = rendered(storage, worker, one_chunk)

    (call,) = worker.calls
    assert results == [[1, 2]]
    assert not call.cancelled
    assert result_after in worker.listed_at
    assert "no worker took the chunk" not in capsys.readouterr().out


def test_later_chunk_is_called_where_the_chunk_before_it_ended(
    storage: LocalFolderStorage,
) -> None:
    six_chunks = replace(SPEC, frame_end=12)
    worker = WorkersInRegionsAndOut(Clock(), lambda start: NEVER, rounds=3)

    results, _ = rendered(storage, worker, six_chunks)

    assert results == [[start, start + 1] for start in (1, 3, 5, 7, 9, 11)]
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == [1, 3, 5, 7, 9, 11]
    assert worker.clock.now < 2 * 30


def test_later_chunk_stays_in_the_regions_while_only_another_worker_came_from_outside(
    storage: LocalFolderStorage,
) -> None:
    six_chunks = replace(SPEC, frame_end=12)
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: NEVER if start == 3 else 1.0, rounds=20
    )

    rendered(storage, worker, six_chunks)

    assert worker.went(IN_REGIONS)[:2] == [1, 3]
    assert worker.went(ANYWHERE)[0] == 3
    assert sorted(worker.went(IN_REGIONS)[2:] + worker.went(ANYWHERE)[1:]) == [
        5,
        7,
        9,
        11,
    ]
    assert len(worker.went(IN_REGIONS)) > 2
    assert len(worker.went(ANYWHERE)) > 1


def test_chunk_is_not_called_again_while_modal_does_not_list_the_calls(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(
        Clock(), lambda start: 90.0, listing=ConnectionError("no answer")
    )

    results, _ = rendered(storage, worker)

    assert results == [[1, 2], [3, 4]]
    assert worker.clock.now >= 90
    assert IN_REGIONS in worker.asked_of_modal
    assert worker.went(ANYWHERE) == []


def test_seconds_a_chunk_waits_for_a_worker_in_its_regions_can_be_set(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: NEVER, rounds=3)

    rendered(storage, worker, second_try_seconds=5.0)

    waited, again = worker.calls[0], worker.calls[2]
    confirmed_after = 5 + LIST_CATCHES_UP_SECONDS
    assert 0 <= again.went - waited.went - confirmed_after < 2 * second_try.LOOK_SECONDS


def test_chunks_are_called_once_where_modal_lists_no_calls(
    storage: LocalFolderStorage,
) -> None:
    worker = WorkersInRegionsAndOut(Clock(), lambda start: 60.0)

    results = render_on_workers(
        storage,
        "job-a",
        None,
        SPEC,
        SPEC.chunks(),
        tasks={"5.2.5": worker},
        clock=worker.clock,
    )

    assert results == [[1, 2], [3, 4]]
    assert worker.went(IN_REGIONS) == [1, 3]
    assert worker.went(ANYWHERE) == []
