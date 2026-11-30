from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from berd.backends.container_cap import (
    CAP_NOT_SET,
    CAPPED,
    NOT_CAPPED,
    CapOfAJob,
    set_on_modal,
)

WORKERS = 4
FIRST_WAY, SECOND_WAY = "in the regions", "anywhere"


class Recorded:
    def __init__(self, refused: tuple[tuple[str, int], ...] = ()) -> None:
        self.refused = refused
        self.set: list[tuple[str, int]] = []
        self.told: list[str] = []
        self.to_do: list[Callable[[], object]] = []

    def set_cap(self, function: str, containers: int) -> None:
        if (function, containers) in self.refused:
            raise PermissionError(f"Modal refuses {containers} for {function}")
        self.set.append((function, containers))

    def cap(self, beside: bool = False) -> CapOfAJob:
        if beside:
            return CapOfAJob(WORKERS, self.set_cap, self.to_do.append, self.told.append)
        return CapOfAJob(WORKERS, self.set_cap, tell=self.told.append)


ONE_WAY = {0: FIRST_WAY}
TWO_WAYS = {0: FIRST_WAY, 1: SECOND_WAY}


def test_functions_keep_all_their_containers_while_a_chunk_waits_to_be_handed_out() -> (
    None
):
    recorded = Recorded()
    cap = recorded.cap()

    for to_hand_out, out in ((6, [0, 0, 0, 0]), (2, [0, 0, 0]), (1, [0, 0, 0, 0])):
        cap.look(to_hand_out, out, ONE_WAY)

    assert (recorded.set, recorded.told) == ([], [])


def test_nothing_is_done_beside_while_there_is_nothing_to_ask_modal_for() -> None:
    recorded = Recorded()
    cap = recorded.cap(beside=True)

    cap.look(6, [0, 0, 0, 0], TWO_WAYS)
    cap.look(0, [0, 0, 0, 0], TWO_WAYS)

    assert recorded.to_do == []
    assert recorded.told == [CAPPED]


def test_function_may_have_as_many_containers_as_chunks_are_out_once_all_are_handed_out() -> (
    None
):
    recorded = Recorded()
    cap = recorded.cap()

    for out in ([0, 0, 0, 0], [0, 0, 0], [0, 0, 0], [0], []):
        cap.look(0, out, ONE_WAY)

    assert recorded.set == [(FIRST_WAY, 3), (FIRST_WAY, 1)]
    assert recorded.told == [
        "every chunk is handed out, so the workers of the job may have as many "
        "containers as chunks are out, and no more"
    ]
    assert recorded.told == [CAPPED]


def test_function_may_always_have_one_container() -> None:
    recorded = Recorded()
    cap = recorded.cap()

    cap.look(0, [], ONE_WAY)
    cap.look(0, [], ONE_WAY)

    assert recorded.set == [(FIRST_WAY, 1)]


def test_function_of_a_later_way_has_room_for_the_chunks_of_the_ways_before_it() -> (
    None
):
    recorded = Recorded()
    cap = recorded.cap()

    cap.look(0, [0, 0, 0], TWO_WAYS)
    cap.look(0, [0, 1, 1], TWO_WAYS)
    cap.look(0, [1], TWO_WAYS)

    assert recorded.set == [
        (FIRST_WAY, 3),
        (SECOND_WAY, 3),
        (FIRST_WAY, 1),
        (SECOND_WAY, 1),
    ]


def test_chunk_that_goes_on_to_the_next_way_finds_room_without_a_request() -> None:
    recorded = Recorded()
    cap = recorded.cap()
    cap.look(0, [0, 0], TWO_WAYS)
    before = list(recorded.set)

    cap.look(0, [0, 1], TWO_WAYS)

    assert before == [(FIRST_WAY, 2), (SECOND_WAY, 2)]
    assert recorded.set == [*before, (FIRST_WAY, 1)]


def test_function_that_is_made_later_is_capped_from_the_look_that_names_it() -> None:
    recorded = Recorded()
    cap = recorded.cap()

    cap.look(0, [0, 0], ONE_WAY)
    cap.look(0, [0, 1], TWO_WAYS)

    assert recorded.set == [(FIRST_WAY, 2), (FIRST_WAY, 1), (SECOND_WAY, 2)]


def test_functions_have_all_their_containers_again_when_chunks_wait_again() -> None:
    recorded = Recorded()
    cap = recorded.cap()

    cap.look(0, [0, 0], ONE_WAY)
    cap.look(3, [0], ONE_WAY)
    cap.look(3, [0], ONE_WAY)
    cap.look(0, [0, 0, 0], ONE_WAY)

    assert recorded.set == [(FIRST_WAY, 2), (FIRST_WAY, WORKERS), (FIRST_WAY, 3)]
    assert recorded.told == [CAPPED, NOT_CAPPED, CAPPED]
    assert NOT_CAPPED == (
        "chunks wait to be handed out again, so the workers of the job may have "
        "all their containers again"
    )


def test_request_that_fails_is_told_and_leaves_the_function_until_the_number_changes() -> (
    None
):
    recorded = Recorded(refused=((FIRST_WAY, 2),))
    cap = recorded.cap()

    for out in ([0, 0], [0, 0], [0, 0], [0]):
        cap.look(0, out, TWO_WAYS)

    assert recorded.set == [(SECOND_WAY, 2), (FIRST_WAY, 1), (SECOND_WAY, 1)]
    assert recorded.told[1:] == [
        "the job process could not set how many containers its workers may have: "
        "PermissionError('Modal refuses 2 for in the regions')"
    ]
    assert recorded.told[1].startswith(CAP_NOT_SET)


def test_requests_are_made_beside_the_look_and_ask_for_what_is_wanted_by_then() -> None:
    recorded = Recorded()
    cap = recorded.cap(beside=True)

    for out in ([0, 0, 0], [0, 0], [0]):
        cap.look(0, out, ONE_WAY)
    waiting, made_by_the_looks = len(recorded.to_do), list(recorded.set)
    recorded.to_do.pop()()
    cap.look(0, [0], ONE_WAY)
    nothing_new = len(recorded.to_do)
    cap.look(0, [], ONE_WAY)

    assert (waiting, made_by_the_looks) == (1, [])
    assert recorded.set == [(FIRST_WAY, 1)]
    assert nothing_new == 0
    assert len(recorded.to_do) == 0


def test_look_while_requests_are_made_has_its_number_asked_for_by_the_same_work() -> (
    None
):
    recorded = Recorded()
    cap = recorded.cap(beside=True)
    cap.look(0, [0, 0, 0], ONE_WAY)

    def looks_meanwhile(function: str, containers: int) -> None:
        recorded.set.append((function, containers))
        if containers == 3:
            cap.look(0, [0, 0], ONE_WAY)

    cap.set_cap = looks_meanwhile
    recorded.to_do.pop()()

    assert recorded.set == [(FIRST_WAY, 3), (FIRST_WAY, 2)]
    assert recorded.to_do == []


def test_cap_is_set_on_modal_as_the_most_containers_of_the_function() -> None:
    asked: list[dict[str, Any]] = []
    function = SimpleNamespace(
        autoscaler=SimpleNamespace(update=lambda **settings: asked.append(settings))
    )

    set_on_modal(function, 3)
    set_on_modal(function, 1)

    assert asked == [{"max_containers": 3}, {"max_containers": 1}]
