import pytest

from berd.backends.cost_limit import (
    JOB_PROCESS_SECONDS,
    LEFT_ALONE_SECONDS,
    STOPPED_SECONDS,
    TAKEN_LATE_SECONDS,
    CostMeter,
    about,
    count_lost,
    dollars,
    of_its_own_container,
    outside_chunks,
    reached,
)
from berd.backends.job_process import JobFailedError
from berd.backends.modal_prices import (
    BROAD_REGION_TIMES,
    CPU_CORE_SECOND,
    GPU_SECOND,
    MEMORY_GIB_SECOND,
    NARROW_REGION_TIMES,
    NoPriceError,
    container_second,
    times_for_regions,
)

JOB_SECOND = 0.001
WORKER_SECOND = 0.01


class Clock:
    def __init__(self) -> None:
        self.now = 500.0

    def __call__(self) -> float:
        return self.now

    def after(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.mark.parametrize(
    ("amount", "text"),
    [
        (1, "$1.00"),
        (12.5, "$12.50"),
        (0.002, "$0.002"),
        (0.05, "$0.05"),
        (3.14159, "$3.1416"),
    ],
)
def test_amount_reads_as_dollars_and_cents_with_the_smaller_digits_it_has(
    amount: float, text: str
) -> None:
    assert dollars(amount) == text


@pytest.mark.parametrize(
    ("amount", "text"), [(3.1743, "$3.17"), (0.1, "$0.10"), (0.0123, "$0.0123")]
)
def test_estimated_amount_is_told_to_the_cent_and_closer_below_ten_cents(
    amount: float, text: str
) -> None:
    assert about(amount) == text


def test_meter_counts_the_job_process_and_each_worker_for_the_time_between_counts(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)

    meter.count(3)
    assert meter.spent == 0
    clock.after(10)
    meter.count(3)
    clock.after(5)
    meter.count(0)

    assert meter.spent == pytest.approx(10 * (0.001 + 3 * 0.01) + 5 * 0.001)


def test_meter_keeps_the_seconds_it_has_seen_workers_at_work(clock: Clock) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)

    meter.count(3)
    clock.now += 10
    meter.count(3)
    clock.now += 5
    meter.count(1)
    meter.add(2.5)
    clock.now += 100
    meter.count(0)
    meter.add_containers(4)

    assert meter.worker_seconds == 3 * 10 + 1 * 5 + 2.5


def test_meter_stops_the_job_when_the_limit_is_reached_and_says_how_to_raise_it(
    clock: Clock,
) -> None:
    meter = CostMeter(0.5, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(4)
    clock.after(12)
    meter.count(4)
    clock.after(1)

    with pytest.raises(JobFailedError) as stopped:
        meter.count(4)

    assert meter.spent == pytest.approx(13 * 0.041)
    assert str(stopped.value) == (
        "The job reached its cost limit of $0.50, and its workers were stopped. "
        "To render the whole job, submit the snapshot again with a higher limit: "
        "`berd submit --max-cost`, or BERD_MAX_COST."
    )


def test_job_at_its_limit_says_what_the_whole_costs_where_the_meter_is_told() -> None:
    clock = Clock()
    meter = CostMeter(0.5, 0.001, 0.01, clock)
    asked: list[float] = []

    def the_whole_costs() -> str:
        asked.append(meter.spent)
        return "The first 3 frames took 12 seconds each. At that rate the whole job costs about $0.80."

    meter.the_whole_costs = the_whole_costs
    meter.count(4)
    clock.after(12)
    meter.count(4)
    clock.after(1)

    with pytest.raises(JobFailedError) as stopped:
        meter.count(4)

    assert asked == [pytest.approx(13 * 0.041)]
    assert str(stopped.value) == (
        "The job reached its cost limit of $0.50, and its workers were stopped. "
        "The first 3 frames took 12 seconds each. At that rate the whole job "
        "costs about $0.80. To render the whole job, submit the snapshot again "
        "with a higher limit: `berd submit --max-cost`, or BERD_MAX_COST."
    )


def test_job_at_its_limit_is_stopped_with_the_plain_sentence_where_the_whole_cannot_be_said() -> (
    None
):
    clock = Clock()
    meter = CostMeter(0.5, 0.001, 0.01, clock)

    def fails() -> str:
        raise OSError("the volume is away")

    meter.the_whole_costs = fails
    meter.count(4)
    clock.after(13)

    with pytest.raises(JobFailedError) as stopped:
        meter.count(4)

    assert str(stopped.value) == str(reached(0.5))
    assert str(reached(0.5, "")) == str(reached(0.5))


def test_seconds_of_a_worker_that_were_not_counted_are_added_and_can_reach_the_limit(
    clock: Clock,
) -> None:
    meter = CostMeter(0.05, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)

    meter.add(1.5)
    assert meter.spent == pytest.approx(1.5 * WORKER_SECOND)
    meter.add(4)

    with pytest.raises(JobFailedError, match="reached its cost limit"):
        meter.count(0)


def test_worker_container_is_counted_15_seconds_when_it_is_stopped_and_30_when_not() -> (
    None
):
    assert (STOPPED_SECONDS, LEFT_ALONE_SECONDS) == (15, 30)
    assert outside_chunks(1, WORKER_SECOND) == pytest.approx(0.30)
    assert outside_chunks(4, WORKER_SECOND) == pytest.approx(1.20)
    assert outside_chunks(4, WORKER_SECOND, STOPPED_SECONDS) == pytest.approx(0.60)
    assert outside_chunks(0, WORKER_SECOND) == 0


def test_start_and_stay_of_a_worker_container_are_counted_once_when_it_is_told(
    clock: Clock,
) -> None:
    meter = CostMeter(0.8, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)

    meter.add_containers(2)
    meter.add_containers(0)
    meter.count(2)

    assert meter.containers == 2
    assert meter.spent == pytest.approx(2 * 30 * WORKER_SECOND)
    meter.add_containers(1)
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        meter.count(2)
    assert meter.containers == 3


def test_meter_of_a_job_whose_containers_are_stopped_counts_15_seconds_for_each(
    clock: Clock,
) -> None:
    meter = CostMeter(
        1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=STOPPED_SECONDS
    )

    meter.add_containers(2)

    assert meter.spent == pytest.approx(2 * 15 * WORKER_SECOND)
    assert meter.held_for(4) == pytest.approx(4 * 15 * WORKER_SECOND)
    meter.must_hold(6)
    with pytest.raises(JobFailedError, match=r"the job's 7 workers and .* \$1\.07, so"):
        meter.must_hold(7)


def test_containers_that_are_left_alone_after_all_are_counted_at_30_seconds_once(
    clock: Clock,
) -> None:
    meter = CostMeter(
        1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=STOPPED_SECONDS
    )
    meter.add_containers(2)

    meter.left_alone()
    meter.left_alone()
    meter.add_containers(1)

    assert meter.spent == pytest.approx(3 * 30 * WORKER_SECOND)
    assert meter.held_for(1) == pytest.approx(30 * WORKER_SECOND)
    meter.add_containers(1)
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        meter.count(0)


def test_containers_whose_chunk_was_taken_from_them_are_counted_at_30_seconds(
    clock: Clock,
) -> None:
    meter = CostMeter(
        1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=STOPPED_SECONDS
    )
    meter.add_containers(4)

    meter.set_aside(3)

    assert meter.spent == pytest.approx((15 + 3 * 30) * WORKER_SECOND)
    assert meter.held_for(1) == pytest.approx(15 * WORKER_SECOND)


def test_containers_that_are_counted_at_30_seconds_already_are_not_counted_more(
    clock: Clock,
) -> None:
    meter = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock)
    meter.add_containers(4)

    meter.set_aside(3)

    assert meter.spent == pytest.approx(4 * 30 * WORKER_SECOND)


DEARER_WORKER_SECOND = 0.03


def test_workers_that_do_not_cost_the_same_are_counted_at_what_they_cost_together(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)

    clock.after(10)
    meter.count(2, WORKER_SECOND + DEARER_WORKER_SECOND)

    assert meter.spent == pytest.approx(10 * (0.001 + 0.01 + 0.03))
    clock.after(10)
    meter.count(2)
    assert meter.spent == pytest.approx(0.41 + 10 * (0.001 + 2 * 0.01))
    clock.after(10)
    meter.count(2, 0.0)
    assert meter.spent == pytest.approx(0.62 + 10 * 0.001)


def test_seconds_of_a_worker_are_added_at_the_price_that_is_named_for_it(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)

    meter.add(4, DEARER_WORKER_SECOND)
    meter.add(4)

    assert meter.spent == pytest.approx(4 * 0.03 + 4 * 0.01)


def test_container_is_held_at_the_price_named_for_it_also_when_it_is_left_alone(
    clock: Clock,
) -> None:
    meter = CostMeter(
        None, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=STOPPED_SECONDS
    )

    meter.add_containers(2)
    meter.add_containers(1, DEARER_WORKER_SECOND)

    assert meter.containers == 3
    assert meter.spent == pytest.approx(15 * (2 * 0.01 + 0.03))
    meter.left_alone()
    assert meter.spent == pytest.approx(30 * (2 * 0.01 + 0.03))


def test_container_whose_chunk_was_taken_is_set_aside_at_the_price_named_for_it(
    clock: Clock,
) -> None:
    meter = CostMeter(
        None, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=STOPPED_SECONDS
    )

    meter.set_aside(1, DEARER_WORKER_SECOND)
    meter.set_aside(1)

    assert meter.spent == pytest.approx(15 * (0.03 + 0.01))


def test_limit_must_be_above_what_its_workers_hold_at_the_price_named_for_them(
    clock: Clock,
) -> None:
    meter = CostMeter(0.5, JOB_SECOND, WORKER_SECOND, clock)

    meter.must_hold(1)
    with pytest.raises(JobFailedError, match=r"the job's 1 worker and .* \$0\.92"):
        meter.must_hold(1, DEARER_WORKER_SECOND)


def test_meter_tells_when_a_share_of_its_limit_is_spent(clock: Clock) -> None:
    meter = CostMeter(2.0, JOB_SECOND, WORKER_SECOND, clock)

    meter.add(49)
    assert not meter.has_spent(0.25)
    meter.add(1)
    assert meter.has_spent(0.25)
    assert not meter.has_spent(0.26)


def test_meter_without_a_limit_has_spent_no_share_of_it(clock: Clock) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)

    meter.add(1_000_000)

    assert not meter.has_spent(0.25)


@pytest.mark.parametrize(("limit", "workers"), [(0.33, 1), (2.0, 4), (None, 10)])
def test_limit_above_what_is_held_for_the_start_and_stay_of_its_workers_is_let_through(
    clock: Clock, limit: float | None, workers: int
) -> None:
    meter = CostMeter(limit, JOB_SECOND, WORKER_SECOND, clock)

    meter.must_hold(workers)

    assert meter.spent == 0


def test_limit_that_the_start_and_stay_of_the_workers_use_up_is_refused_with_the_sum(
    clock: Clock,
) -> None:
    with pytest.raises(JobFailedError) as refused:
        CostMeter(0.5, JOB_SECOND, WORKER_SECOND, clock).must_hold(2)
    with pytest.raises(JobFailedError, match=r"the job's 1 worker and .* \$0\.32, so"):
        CostMeter(0.3, JOB_SECOND, WORKER_SECOND, clock).must_hold(1)

    assert str(refused.value) == (
        "The cost limit of $0.50 is not above what is held of it for the start and "
        "the stay of the job's 2 workers and of its job process, $0.62, so no "
        "worker was started. Submit the snapshot again with a higher limit or fewer "
        "workers: `berd submit --max-cost` and `--max-workers`, or BERD_MAX_COST "
        "and BERD_MAX_WORKERS."
    )


def test_limit_must_be_above_what_the_workers_and_the_job_process_hold_together(
    clock: Clock,
) -> None:
    of_two_workers, of_the_job_process = 2 * 30 * WORKER_SECOND, 20 * JOB_SECOND
    together = of_two_workers + of_the_job_process

    for at_or_below in (of_two_workers, of_two_workers + 0.01, together):
        with pytest.raises(JobFailedError, match="so no worker was started"):
            CostMeter(at_or_below, JOB_SECOND, WORKER_SECOND, clock).must_hold(2)
    CostMeter(together + 0.0001, JOB_SECOND, WORKER_SECOND, clock).must_hold(2)


@pytest.mark.parametrize("workers", [1, 4, 50])
def test_smallest_limit_that_is_let_through_is_not_reached_by_the_first_count_alone(
    clock: Clock, workers: int
) -> None:
    its_own = of_its_own_container(JOB_SECOND)
    refused = its_own + workers * 15 * WORKER_SECOND
    just_above = refused + 1e-9

    def meter(limit: float) -> CostMeter:
        return CostMeter(
            limit, JOB_SECOND, WORKER_SECOND, clock, spent=its_own, seconds_outside=15
        )

    with pytest.raises(JobFailedError, match="so no worker was started"):
        meter(refused).must_hold(workers)
    let_through = meter(just_above)
    let_through.must_hold(workers)
    let_through.holds_for(workers)
    let_through.count(0)

    assert let_through.spent + let_through.held == pytest.approx(refused)
    clock.after(1)
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        let_through.count(0)


def test_meter_without_a_limit_only_counts(clock: Clock) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(10)
    clock.after(1_000_000)

    meter.count(10)

    assert meter.spent == pytest.approx(1_000_000 * 0.101)


def test_container_costs_its_cores_its_memory_and_its_gpu_for_each_second() -> None:
    assert container_second(20, 8192) == pytest.approx(
        20 * CPU_CORE_SECOND + 8 * MEMORY_GIB_SECOND
    )
    assert container_second(20, 8192, "RTX-PRO-6000") == pytest.approx(
        container_second(20, 8192) + GPU_SECOND["RTX-PRO-6000"]
    )
    assert container_second(1, 2048, None) == pytest.approx(0.00001754)


def test_container_with_a_narrow_region_costs_one_and_three_quarters_of_its_price() -> (
    None
):
    assert NARROW_REGION_TIMES == 1.75
    assert container_second(1, 2048, region_times=NARROW_REGION_TIMES) == pytest.approx(
        1.75 * 0.00001754
    )
    assert container_second(
        4, 8192, "RTX-PRO-6000", region_times=NARROW_REGION_TIMES
    ) == pytest.approx(1.75 * container_second(4, 8192, "RTX-PRO-6000"))


@pytest.mark.parametrize(
    ("regions", "times"),
    [
        ((), 1.0),
        (("us-east",), 1.75),
        (("us",), 1.15),
        (("us", "eu"), 1.15),
        (("us-east", "us-west"), 1.75),
        (("us", "us-east"), 1.15),
        (("ap", "me"), 1.15),
    ],
    ids=["none", "narrow", "broad", "two broad", "two narrow", "both", "broad first"],
)
def test_price_of_a_container_in_regions_is_times_the_least_of_what_each_costs(
    regions: tuple[str, ...], times: float
) -> None:
    assert (BROAD_REGION_TIMES, NARROW_REGION_TIMES) == (1.15, 1.75)
    assert times_for_regions(regions) == times


def test_gpu_without_a_price_is_refused_with_the_ones_that_have_one() -> None:
    with pytest.raises(
        NoPriceError, match="no price for the GPU 'RTX-9090'"
    ) as refused:
        container_second(20, 8192, "RTX-9090")

    assert "T4, L4, A10" in str(refused.value)


def test_container_that_took_a_cancelled_call_counts_40_seconds_and_is_no_worker_of_the_job(
    clock: Clock,
) -> None:
    meter = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock)

    meter.took_a_cancelled_call(1)
    meter.took_a_cancelled_call(2)

    assert TAKEN_LATE_SECONDS == LEFT_ALONE_SECONDS + 10 == 40
    assert meter.spent == pytest.approx(3 * 40 * WORKER_SECOND)
    assert (meter.worker_seconds, meter.containers) == (0, 0)


def test_meter_goes_on_from_what_an_earlier_one_kept_and_what_came_since(
    clock: Clock,
) -> None:
    before = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    before.count(0)
    before.add_containers(2)
    before.add(7.0)
    clock.after(10)
    before.count(2)
    kept = before.kept()
    after = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, Clock())

    after.go_on_from(kept, more=0.05)

    assert kept == {
        "spent": pytest.approx(2 * 15 * 0.01 + 7 * 0.01 + 10 * (0.001 + 2 * 0.01)),
        "seconds_outside": 15.0,
        "containers": 2,
        "containers_a_second": pytest.approx(0.02),
        "worker_seconds": pytest.approx(27.0),
        "for_workers": pytest.approx(2 * 15 * 0.01 + 7 * 0.01 + 10 * 2 * 0.01),
        "taken_off": 0.0,
        "share": 1.0,
        "waiting": 0,
        "waiting_a_second": 0.0,
    }
    assert after.spent == pytest.approx(before.spent + 0.05)
    assert (after.containers, after.seconds_outside) == (2, 15.0)
    assert type(after.containers) is int
    assert after.containers_a_second == before.containers_a_second
    assert after.worker_seconds == before.worker_seconds
    assert after.kept() == {**kept, "spent": pytest.approx(kept["spent"] + 0.05)}


def test_meter_that_goes_on_counts_no_time_of_its_own_before_its_first_count(
    clock: Clock,
) -> None:
    meter = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock)
    meter.go_on_from(
        {
            "spent": 0.4,
            "seconds_outside": 15.0,
            "containers": 1,
            "containers_a_second": 0.01,
            "worker_seconds": 3.0,
        }
    )

    clock.after(100)
    meter.count(1)
    clock.after(10)
    meter.count(1)

    assert meter.spent == pytest.approx(0.4 + 10 * (JOB_SECOND + WORKER_SECOND))


def test_meter_that_goes_on_from_a_count_at_its_limit_stops_the_job_there(
    clock: Clock,
) -> None:
    meter = CostMeter(0.5, JOB_SECOND, WORKER_SECOND, clock)
    below = CostMeter(0.5, JOB_SECOND, WORKER_SECOND, clock)
    below.go_on_from(
        {
            "spent": 0.45,
            "seconds_outside": 15.0,
            "containers": 1,
            "containers_a_second": 0.01,
            "worker_seconds": 3.0,
        },
        more=0.049,
    )

    with pytest.raises(JobFailedError, match=r"reached its cost limit of \$0\.50"):
        meter.go_on_from(
            {
                "spent": 0.45,
                "seconds_outside": 15.0,
                "containers": 1,
                "containers_a_second": 0.01,
                "worker_seconds": 3.0,
            },
            more=0.05,
        )


def test_job_of_which_no_count_is_left_counts_as_dearly_as_it_can_have_been(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    meter.add(3.0)

    meter.at_the_most(seconds=100.0, workers=4)

    assert meter.spent == pytest.approx(
        100 * (JOB_SECOND + 4 * WORKER_SECOND)
        + 4 * 15 * WORKER_SECOND
        + JOB_PROCESS_SECONDS * JOB_SECOND
    )
    assert meter.worker_seconds == 400.0
    assert (meter.containers, meter.containers_a_second) == (4, 4 * WORKER_SECOND)
    left_alone = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    left_alone.at_the_most(seconds=100.0, workers=4)
    assert left_alone.spent == pytest.approx(meter.spent + 4 * 15 * WORKER_SECOND)


def test_job_whose_count_is_lost_for_good_says_why_it_was_stopped() -> None:
    assert str(count_lost(1.0)) == (
        "Modal started the job process again, and neither what the job had cost "
        "by then nor when it was submitted could be read. So the whole cost limit "
        "of $1.00 counts as spent, and the job was stopped. Submit the snapshot "
        "again."
    )


def test_job_counted_at_the_most_that_is_at_its_limit_is_stopped_there(
    clock: Clock,
) -> None:
    meter = CostMeter(4.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)

    meter.at_the_most(seconds=80.0, workers=4)
    with pytest.raises(JobFailedError, match=r"reached its cost limit of \$4\.00"):
        meter.at_the_most(seconds=90.0, workers=4)


def test_measure_takes_the_workers_at_its_share_for_as_much_as_it_tells_of(
    clock: Clock,
) -> None:
    """Two workers counted for 20 seconds; the measure has seen 15 of them, at 40% of the price."""
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    clock.after(20)
    meter.count(2)

    meter.measured(0.4, told=15 * 2 * 0.01)

    of_the_job_process = 20 * 0.001
    assert meter.for_workers == pytest.approx(0.4)
    assert meter.spent == pytest.approx(of_the_job_process + 0.4 * 0.3 + 0.1)
    assert meter.taken_off == pytest.approx(0.6 * 0.3)
    assert meter.share == 0.4


def test_what_the_measure_has_not_told_of_stays_as_it_was_counted(clock: Clock) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    clock.after(20)
    meter.count(2)

    meter.measured(0.4, told=0.0)

    assert meter.spent == pytest.approx(20 * (0.001 + 0.02))
    assert meter.taken_off == 0.0


def test_measure_that_tells_of_more_than_was_counted_counts_the_more_at_its_share(
    clock: Clock,
) -> None:
    """Modal saw 100 seconds of containers where the count held 40."""
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    clock.after(20)
    meter.count(2)

    meter.measured(0.5, told=100 * 0.01)
    above_what_was_counted = meter.spent
    meter.measured(0.25, told=100 * 0.01)

    of_the_job_process = 20 * 0.001
    assert above_what_was_counted == pytest.approx(of_the_job_process + 0.5)
    assert above_what_was_counted > of_the_job_process + meter.for_workers
    assert meter.spent == pytest.approx(of_the_job_process + 0.25)
    assert meter.taken_off == pytest.approx(0.4 - 0.25)


def test_measure_takes_nothing_off_what_the_job_process_itself_costs(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    clock.after(100)
    meter.count(0)

    meter.measured(0.25, told=0.0)

    assert meter.spent == pytest.approx(100 * 0.001)
    assert (meter.for_workers, meter.taken_off) == (0.0, 0.0)


def test_everything_that_is_counted_for_a_worker_is_what_a_measure_takes_off_from(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    meter.count(0)
    meter.add_containers(2)
    meter.add(7.0)
    meter.set_aside(1)
    meter.took_a_cancelled_call(1)
    clock.after(10)
    meter.count(2)
    meter.left_alone()

    for_workers = (2 * 15 + 7 + 15 + 40 + 10 * 2 + 2 * 15) * 0.01
    assert meter.for_workers == pytest.approx(for_workers)
    assert meter.spent == pytest.approx(for_workers + 10 * 0.001)
    meter.measured(0.5, told=for_workers)
    assert meter.spent == pytest.approx(for_workers / 2 + 10 * 0.001)


def test_whole_is_worked_out_anew_at_each_measure_so_what_was_taken_off_can_be_put_back(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    clock.after(10)
    meter.count(2)
    meter.measured(0.25, told=0.2)
    with_a_quarter = meter.spent

    meter.measured(0.75, told=0.2)
    with_three_quarters = meter.spent
    meter.measured(0.75, told=0.1)

    assert with_a_quarter == pytest.approx(10 * (0.001 + 0.25 * 0.02))
    assert with_three_quarters == pytest.approx(10 * (0.001 + 0.75 * 0.02))
    assert meter.spent == pytest.approx(10 * 0.001 + 0.75 * 0.1 + 0.1)
    assert meter.taken_off == pytest.approx(0.25 * 0.1)


def test_measure_above_what_a_worker_is_counted_at_takes_nothing_off_and_adds_nothing(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    clock.after(10)
    meter.count(2)

    meter.measured(1.2, told=0.2)

    assert meter.spent == pytest.approx(10 * (0.001 + 0.02))
    assert (meter.taken_off, meter.share) == (0.0, 1.0)


def test_job_is_stopped_at_its_limit_by_what_is_left_after_the_measure(
    clock: Clock,
) -> None:
    meter = CostMeter(0.6, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    for seconds in (10, 20, 30, 40):
        clock.after(10)
        meter.count(2)
        meter.measured(0.5, told=seconds * 0.02)
    assert meter.spent == pytest.approx(40 * (0.001 + 0.5 * 0.02))

    meter.measured(1.0, told=40 * 0.02)

    assert meter.spent == pytest.approx(40 * (0.001 + 0.02))
    with pytest.raises(JobFailedError, match="reached its cost limit"):
        meter.count(2)


@pytest.mark.parametrize("told_of", [0.0, 0.5, 1.0, 1.5])
def test_what_is_left_after_a_measure_is_never_below_its_share_of_what_was_counted_or_told(
    clock: Clock, told_of: float
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    for counts, share in enumerate((0.3, 0.8, 0.5, 0.25, 1.0, 0.4), start=1):
        clock.after(7)
        meter.count(3)
        told = told_of * meter.for_workers
        meter.measured(share, told)

        for_workers = meter.spent - JOB_SECOND * 7 * counts
        assert for_workers >= share * max(meter.for_workers, told) - 1e-12
        assert for_workers >= share * told + (meter.for_workers - told) - 1e-12


def test_meter_that_goes_on_keeps_what_a_measure_took_off_and_works_it_out_anew_from_there(
    clock: Clock,
) -> None:
    before = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    before.count(0)
    clock.after(30)
    before.count(2)
    before.measured(0.5, told=0.5)
    kept = before.kept()
    after = CostMeter(None, JOB_SECOND, WORKER_SECOND, Clock())

    after.go_on_from(kept, more=0.5, of_it_for_workers=0.45)
    as_it_went_on = after.spent
    after.measured(0.5, told=0.9)

    assert (kept["taken_off"], kept["for_workers"], kept["share"]) == (
        pytest.approx(0.25),
        pytest.approx(0.6),
        0.5,
    )
    assert as_it_went_on == pytest.approx(before.spent + 0.5)
    assert after.for_workers == pytest.approx(0.6 + 0.45)
    assert after.spent == pytest.approx(30 * 0.001 + 0.05 + 0.5 * 0.9 + 0.15)
    assert after.taken_off == pytest.approx(0.45)


def test_meter_that_goes_on_from_a_count_kept_without_a_measure_has_nothing_taken_off(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)

    meter.go_on_from(
        {
            "spent": 0.4,
            "seconds_outside": 15.0,
            "containers": 2,
            "containers_a_second": 0.02,
            "worker_seconds": 30.0,
        }
    )

    assert meter.spent == 0.4
    assert (meter.for_workers, meter.taken_off, meter.share) == (0.0, 0.0, 1.0)
    meter.measured(0.25, told=0.0)
    assert (meter.spent, meter.taken_off, meter.share) == (0.4, 0.0, 0.25)


def test_job_counted_at_the_most_has_nothing_taken_off_until_it_is_measured_again(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)
    meter.count(0)
    clock.after(10)
    meter.count(2)
    meter.measured(0.5, told=0.2)

    meter.at_the_most(100.0, 3)

    for_workers = 100 * 3 * 0.01 + 3 * 30 * 0.01
    assert meter.spent == pytest.approx((100 + 20) * 0.001 + for_workers)
    assert (meter.for_workers, meter.taken_off) == (pytest.approx(for_workers), 0.0)


def test_calls_that_wait_hold_the_start_and_stay_of_a_container_each_and_count_nothing(
    clock: Clock,
) -> None:
    meter = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    meter.count(0)

    meter.holds_for(3)

    assert meter.held == pytest.approx(3 * 15 * WORKER_SECOND)
    assert (meter.waiting, meter.waiting_a_second) == (3, pytest.approx(0.03))
    assert (meter.spent, meter.containers, meter.for_workers) == (0.0, 0, 0.0)
    meter.count(0)


def test_calls_that_wait_for_workers_of_other_prices_hold_at_what_those_cost(
    clock: Clock,
) -> None:
    meter = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)

    meter.holds_for(2, a_second=0.01 + 0.04)

    assert meter.held == pytest.approx(15 * 0.05)
    assert meter.waiting == 2


def test_what_is_held_is_for_the_calls_that_wait_now_and_not_for_those_before(
    clock: Clock,
) -> None:
    meter = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    meter.holds_for(4)

    meter.holds_for(1)
    assert meter.held == pytest.approx(15 * WORKER_SECOND)

    meter.holds_for(0)
    assert (meter.held, meter.waiting, meter.waiting_a_second) == (0.0, 0, 0.0)


def test_job_is_stopped_when_what_is_spent_and_what_is_held_reach_its_limit_together(
    clock: Clock,
) -> None:
    held = 2 * 15 * WORKER_SECOND
    meter = CostMeter(held + 0.1, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15)
    meter.count(1)
    meter.holds_for(2)
    clock.after(9)
    meter.count(1)
    assert meter.spent == pytest.approx(9 * (JOB_SECOND + WORKER_SECOND))
    assert meter.spent + meter.held < 0.4

    clock.after(1)
    with pytest.raises(JobFailedError, match=r"reached its cost limit of \$0\.40"):
        meter.count(1)

    assert meter.spent < 0.4 <= meter.spent + meter.held


def test_job_with_the_same_spent_and_nothing_held_goes_on_below_its_limit(
    clock: Clock,
) -> None:
    held = 2 * 15 * WORKER_SECOND
    meter = CostMeter(held + 0.1, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15)
    meter.count(1)
    meter.holds_for(2)
    clock.after(9)
    meter.count(1)
    meter.holds_for(0)

    clock.after(1)
    meter.count(1)

    assert meter.spent == pytest.approx(10 * (JOB_SECOND + WORKER_SECOND))


def test_meter_without_a_limit_holds_and_stops_no_job(clock: Clock) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock)

    meter.holds_for(1000)
    meter.count(0)

    assert meter.held == pytest.approx(1000 * 30 * WORKER_SECOND)


def test_calls_that_wait_hold_30_seconds_each_once_containers_are_left_alone(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    meter.holds_for(2)

    meter.left_alone()

    assert meter.held == pytest.approx(2 * 30 * WORKER_SECOND)


def test_calls_that_wait_are_counted_as_a_container_each_and_hold_nothing_more(
    clock: Clock,
) -> None:
    meter = CostMeter(None, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    meter.add_containers(1)
    meter.holds_for(3, a_second=0.01 + 0.01 + 0.04)
    counted_and_held = meter.spent + meter.held

    meter.counts_those_that_wait()

    assert meter.spent + meter.held == pytest.approx(counted_and_held)
    assert meter.spent == pytest.approx(15 * 0.01 + 15 * 0.06)
    assert meter.for_workers == pytest.approx(meter.spent)
    assert (meter.containers, type(meter.containers)) == (4, int)
    assert meter.containers_a_second == pytest.approx(0.01 + 0.06)
    assert (meter.held, meter.waiting, meter.waiting_a_second) == (0.0, 0, 0.0)
    meter.counts_those_that_wait()
    assert meter.containers == 4


def test_what_is_kept_of_a_meter_says_how_many_calls_wait_and_what_their_workers_cost(
    clock: Clock,
) -> None:
    meter = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    meter.holds_for(2, a_second=0.05)

    kept = meter.kept()

    assert (kept["waiting"], kept["waiting_a_second"]) == (2, 0.05)
    assert kept["spent"] == 0.0


def test_meter_that_goes_on_counts_a_container_for_each_call_that_waited_then(
    clock: Clock,
) -> None:
    before = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    before.add_containers(1)
    before.holds_for(2, a_second=0.05)
    after = CostMeter(None, JOB_SECOND, WORKER_SECOND, Clock())
    as_it_is_read = {name: float(of) for name, of in before.kept().items()}

    after.go_on_from(as_it_is_read, more=0.1)

    assert after.spent == pytest.approx(15 * 0.01 + 15 * 0.05 + 0.1)
    assert (after.containers, type(after.containers)) == (3, int)
    assert after.containers_a_second == pytest.approx(0.06)
    assert (after.held, after.waiting) == (0.0, 0)
    assert type(after.waiting) is int


def test_meter_that_goes_on_stops_the_job_where_the_calls_that_waited_take_it_to_its_limit(
    clock: Clock,
) -> None:
    before = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock, seconds_outside=15.0)
    before.holds_for(2)
    kept = before.kept()
    assert kept["spent"] == 0.0

    with pytest.raises(JobFailedError, match=r"reached its cost limit of \$0\.30"):
        CostMeter(0.3, JOB_SECOND, WORKER_SECOND, Clock()).go_on_from(kept)


def test_meter_that_goes_on_from_a_count_kept_without_calls_that_wait_holds_for_none(
    clock: Clock,
) -> None:
    meter = CostMeter(1.0, JOB_SECOND, WORKER_SECOND, clock)

    meter.go_on_from(
        {
            "spent": 0.4,
            "seconds_outside": 15.0,
            "containers": 1,
            "containers_a_second": 0.01,
            "worker_seconds": 3.0,
        }
    )

    assert (meter.spent, meter.containers) == (0.4, 1)
    assert (meter.held, meter.waiting, meter.waiting_a_second) == (0.0, 0, 0.0)


def test_container_of_the_job_process_is_counted_20_seconds_at_its_price() -> None:
    assert JOB_PROCESS_SECONDS == 20
    assert of_its_own_container(0.001) == pytest.approx(0.02)
