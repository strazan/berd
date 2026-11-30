import pytest

from berd.backends.job_gpus import DEFAULT_GPU, OFFERED_GPUS, job_gpu
from berd.backends.modal_prices import GPU_SECOND
from berd.core.job import JobError

MEASURED_SECONDS_OF_A_FRAME = {
    "RTX-PRO-6000": 27.6,
    "L40S": 37.9,
    "B200": 75.6,
    "H100": 79.4,
    "H200": 79.4,
}


def test_job_is_offered_the_cards_with_ray_tracing_hardware_that_rendered() -> None:
    assert OFFERED_GPUS == ("RTX-PRO-6000", "L40S", "A10")
    assert set(OFFERED_GPUS) <= set(GPU_SECOND)


def test_gpu_that_is_asked_for_without_a_name_is_the_fastest_card_measured() -> None:
    fastest = min(MEASURED_SECONDS_OF_A_FRAME, key=MEASURED_SECONDS_OF_A_FRAME.get)

    assert job_gpu(True) == DEFAULT_GPU == fastest == "RTX-PRO-6000"


@pytest.mark.parametrize("asked", [None, False, ""])
def test_job_gets_no_gpu_unless_its_submit_asks_for_one(
    asked: bool | str | None,
) -> None:
    assert job_gpu(asked) is None


@pytest.mark.parametrize(
    ("asked", "card"),
    [
        ("RTX-PRO-6000", "RTX-PRO-6000"),
        ("L40S", "L40S"),
        ("A10", "A10"),
        ("l40s", "L40S"),
        ("a10", "A10"),
        (" rtx-pro-6000 ", "RTX-PRO-6000"),
    ],
)
def test_card_that_is_named_is_the_card_of_the_job_in_any_case_of_its_letters(
    asked: str, card: str
) -> None:
    assert job_gpu(asked) == card


@pytest.mark.parametrize(
    "card", ["H100", "H200", "B200", "T4", "L4", "A100-80GB", "A10G", "any", "L40S,A10"]
)
def test_card_that_is_not_offered_is_refused_with_the_cards_that_are(card: str) -> None:
    with pytest.raises(JobError) as refused:
        job_gpu(card)

    assert str(refused.value) == (
        f"{card!r} is not a card a job on Modal is given. Name RTX-PRO-6000, L40S or "
        "A10: those are the cards a render was measured on that have ray-tracing "
        "hardware. A GPU that is asked for without a name is the RTX-PRO-6000."
    )


def test_every_card_measured_on_the_one_frame_that_is_not_offered_costs_more_for_it() -> (
    None
):
    for_a_frame = {
        card: seconds * GPU_SECOND[card]
        for card, seconds in MEASURED_SECONDS_OF_A_FRAME.items()
    }
    offered = [card for card in OFFERED_GPUS if card in for_a_frame]
    assert offered == ["RTX-PRO-6000", "L40S"]
    dearest_offered = max(for_a_frame[card] for card in offered)

    for card in set(for_a_frame) - set(offered):
        assert for_a_frame[card] > 3.5 * dearest_offered
        assert MEASURED_SECONDS_OF_A_FRAME[card] > 2.7 * 27.6


def test_a10_costs_the_least_a_second_of_the_cards_offered_and_a_third_of_those_refused() -> (
    None
):
    assert GPU_SECOND["A10"] == min(GPU_SECOND[card] for card in OFFERED_GPUS)
    for card in ("H100", "H200", "B200"):
        assert GPU_SECOND[card] > 3.5 * GPU_SECOND["A10"]
