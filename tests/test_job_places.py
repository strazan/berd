from berd.backends.job_places import PlacesOfAJob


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
