from dataclasses import replace

from berd.backends.job_places import ChunksOut, GoesOut, HasAChunk, PlacesOfAJob


def test_place_no_chunk_has_had_goes_out_on_the_first_way() -> None:
    places = PlacesOfAJob(workers=3)

    assert [places.way_of_the_next_chunk() for _ in range(3)] == [0, 0, 0]


def test_chunk_that_takes_a_place_goes_out_on_the_way_of_the_chunk_that_left_it() -> (
    None
):
    places = PlacesOfAJob(workers=3)
    places.is_left(2)

    assert places.way_of_the_next_chunk() == 2
    assert places.way_of_the_next_chunk() == 0


def test_places_are_taken_in_the_order_they_were_left() -> None:
    places = PlacesOfAJob(workers=4)
    for way in (1, 0, 2, 1):
        places.is_left(way)

    assert [places.way_of_the_next_chunk() for _ in range(5)] == [1, 0, 2, 1, 0]


def test_place_that_was_left_is_taken_once() -> None:
    places = PlacesOfAJob(workers=2)
    places.is_left(1)
    places.way_of_the_next_chunk()
    places.is_left(1)

    assert [places.way_of_the_next_chunk() for _ in range(2)] == [1, 0]


def test_job_has_a_place_for_each_worker_and_one_while_it_goes_on_with_one_alone() -> (
    None
):
    places = PlacesOfAJob(workers=10)

    assert places.for_chunks() == 10
    assert places.for_chunks(one_alone=False) == 10
    assert places.for_chunks(one_alone=True) == 1
    assert PlacesOfAJob(workers=1).for_chunks(one_alone=True) == 1


W = 10


def next_of(out: ChunksOut, left: list[int] | None = None) -> list[GoesOut]:
    return PlacesOfAJob(W, list(left or [])).next_chunks(out)


def test_job_that_begins_hands_out_a_chunk_with_the_first_card_for_each_place() -> None:
    assert next_of(ChunksOut()) == [GoesOut()] * W


def test_chunks_that_wait_for_the_first_card_alone_hold_the_free_places() -> None:
    waiting = ChunksOut(wait_for_the_first_alone=W, first_card_waits=W)

    assert next_of(waiting) == []


def test_chunks_that_went_on_to_a_later_card_have_their_first_calls_and_need_no_more() -> (
    None
):
    """The first round of a job whose first card has not come: each chunk is out on both."""
    not_taken = ChunksOut(wait_for_a_later=W, first_card_waits=W)
    with_slower_workers = ChunksOut(at_work_on_a_later=W, first_card_waits=W)

    assert next_of(not_taken) == []
    assert next_of(with_slower_workers) == []


def test_place_a_worker_of_the_first_card_left_gets_a_chunk_with_the_first_card() -> (
    None
):
    all_on_the_first = ChunksOut(at_work_on_the_first=W - 1)

    assert next_of(all_on_the_first, left=[0]) == [GoesOut()]


def test_place_a_worker_on_a_later_card_left_gets_a_chunk_with_that_card_alone() -> (
    None
):
    one_left = ChunksOut(at_work_on_a_later=W - 1, first_card_waits=W)

    assert next_of(one_left, left=[1]) == [GoesOut(way=1)]


def test_worker_on_a_later_card_without_a_call_for_the_first_gets_a_chunk_called_ahead() -> (
    None
):
    """Its own call for the first card was ended: it has one frame left."""
    three_ended = ChunksOut(at_work_on_a_later=W, first_card_waits=W - 3)

    assert next_of(three_ended) == [GoesOut(ahead=True)] * 3


def test_no_chunk_is_called_ahead_for_workers_of_the_first_card() -> None:
    assert next_of(ChunksOut(at_work_on_the_first=W)) == []


def test_as_many_calls_wait_for_the_first_card_as_workers_render_on_a_later_and_no_more() -> (
    None
):
    seven_slower = ChunksOut(
        at_work_on_the_first=3,
        at_work_on_a_later=7,
        wait_for_the_first_alone=7,
        first_card_waits=7,
    )

    assert next_of(seven_slower) == []
    assert (
        next_of(replace(seven_slower, wait_for_the_first_alone=5, first_card_waits=5))
        == [GoesOut(ahead=True)] * 2
    )


def test_place_a_first_card_worker_left_is_held_by_a_chunk_that_waits_ahead() -> None:
    """The worker takes the call that waits longest; the chunk handed out for it waits ahead in its turn."""
    one_left = ChunksOut(
        at_work_on_the_first=2,
        at_work_on_a_later=7,
        wait_for_the_first_alone=7,
        first_card_waits=7,
    )

    assert next_of(one_left, left=[0]) == [GoesOut(ahead=True)]


def test_place_left_on_a_later_card_and_its_call_ahead_go_out_together() -> None:
    slower_worker_ended = ChunksOut(
        at_work_on_the_first=3,
        at_work_on_a_later=6,
        wait_for_the_first_alone=6,
        first_card_waits=6,
    )

    assert next_of(slower_worker_ended, left=[1]) == [
        GoesOut(way=1),
        GoesOut(ahead=True),
    ]


def test_place_that_was_left_on_a_later_card_and_is_free_no_more_is_forgotten() -> None:
    """A worker of the first card that came took it."""
    places = PlacesOfAJob(W, [1])
    full = ChunksOut(
        at_work_on_the_first=4,
        at_work_on_a_later=6,
        wait_for_the_first_alone=6,
        first_card_waits=6,
    )

    assert places.next_chunks(full) == []
    assert places.left == []


def test_chunks_to_hand_out_are_the_same_when_asked_again_and_a_place_is_taken_once() -> (
    None
):
    places = PlacesOfAJob(W, [0, 2, 1])
    out = ChunksOut(at_work_on_a_later=W - 2, first_card_waits=W - 2)

    first = places.next_chunks(out)
    assert (
        first
        == places.next_chunks(out)
        == [
            GoesOut(way=2),
            GoesOut(way=1),
            GoesOut(ahead=True),
            GoesOut(ahead=True),
        ]
    )
    places.is_taken(first[0])
    assert places.left == [1]
    places.is_taken(GoesOut(ahead=True))
    assert places.left == [1]


def test_job_with_more_at_work_than_workers_has_no_free_place() -> None:
    one_too_many = ChunksOut(at_work_on_the_first=4, at_work_on_a_later=7)

    assert PlacesOfAJob(W).free(one_too_many) == 0
    assert one_too_many.have_a_place == 11


def has(chunk: str, way: int, seconds: float) -> HasAChunk:
    return HasAChunk(chunk, way, seconds)


def test_no_worker_is_ended_while_no_more_have_a_chunk_than_the_job_has_places() -> (
    None
):
    two = [has("a", 0, 50.0), has("b", 1, 20.0)]

    assert PlacesOfAJob(2).to_end(two) == []
    assert PlacesOfAJob(3).to_end(two) == []


def test_worker_to_end_for_one_too_many_is_the_one_on_a_later_way_that_started_last() -> (
    None
):
    came = has("ahead", 0, 1.0)
    first, last = has("a", 1, 300.0), has("b", 1, 40.0)

    assert PlacesOfAJob(2).to_end([first, last, came]) == [last]
    assert PlacesOfAJob(2).to_end([last, came, first]) == [last]


def test_worker_on_the_latest_way_is_ended_before_one_on_a_way_before_it() -> None:
    came = has("ahead", 0, 1.0)
    on_the_second, on_the_third = has("a", 1, 10.0), has("b", 2, 500.0)

    assert PlacesOfAJob(2).to_end([on_the_second, on_the_third, came]) == [on_the_third]


def test_as_many_workers_are_ended_as_are_too_many() -> None:
    came = [has("ahead 1", 0, 1.0), has("ahead 2", 0, 2.0)]
    slower = [has("a", 1, 300.0), has("b", 1, 40.0), has("c", 1, 90.0)]

    assert PlacesOfAJob(3).to_end([*slower, *came]) == [slower[1], slower[2]]


def test_no_worker_on_the_first_way_is_ended() -> None:
    """More of the first card than the job has places: Modal let one more container come than the function may have."""
    three_of_the_first = [has("a", 0, 300.0), has("b", 0, 40.0), has("c", 0, 1.0)]
    one_slower = [*three_of_the_first, has("d", 1, 70.0)]

    assert PlacesOfAJob(2).to_end(three_of_the_first) == []
    assert PlacesOfAJob(2).to_end(one_slower) == [one_slower[3]]


def test_chunks_that_are_to_take_a_place_go_on_while_a_place_is_free_in_their_order() -> (
    None
):
    one_free = ChunksOut(at_work_on_the_first=3, at_work_on_a_later=6)
    full = ChunksOut(at_work_on_the_first=4, at_work_on_a_later=6)

    assert PlacesOfAJob(W).with_room(one_free, ["a", "b", "c"]) == (["a"], ["b", "c"])
    assert PlacesOfAJob(W).with_room(full, ["a", "b"]) == ([], ["a", "b"])
    assert PlacesOfAJob(W).with_room(ChunksOut(), ["a", "b"]) == (["a", "b"], [])
    assert PlacesOfAJob(W).with_room(one_free, []) == ([], [])
