import pytest

from berd.backends.job_gpus import (
    DEFAULT_GPU,
    IN_ORDER,
    NEXT_CARD_SECONDS,
    OFFERED_GPUS,
    cards_of,
    in_words,
    job_gpu,
)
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
    "card", ["H100", "H200", "B200", "T4", "L4", "A100-80GB", "A10G", "any"]
)
def test_card_that_is_not_offered_is_refused_with_the_cards_that_are(card: str) -> None:
    with pytest.raises(JobError) as refused:
        job_gpu(card)

    assert str(refused.value) == (
        f"{card!r} is not a card a job on Modal is given. Name RTX-PRO-6000, L40S or "
        "A10: those are the cards a render was measured on that have ray-tracing "
        "hardware. A GPU that is asked for without a name is the RTX-PRO-6000, "
        "which can be written RTX PRO 6000 as well."
    )


@pytest.mark.parametrize(
    "asked",
    [
        "RTX PRO 6000",
        "rtx pro 6000",
        " RTX  PRO   6000 ",
        "RTX-PRO 6000",
        "Rtx Pro-6000",
        "RTX\tPRO 6000",
    ],
)
def test_card_whose_name_is_written_with_spaces_for_its_hyphens_is_that_card(
    asked: str,
) -> None:
    assert job_gpu(asked) == "RTX-PRO-6000"


@pytest.mark.parametrize(
    ("asked", "gpu"),
    [
        ("RTX PRO 6000,A10", "RTX-PRO-6000,A10"),
        ("a10, rtx pro 6000", "A10,RTX-PRO-6000"),
        ("L40S , RTX PRO 6000 , A10", "L40S,RTX-PRO-6000,A10"),
    ],
)
def test_card_named_with_spaces_among_several_is_that_card_in_its_place(
    asked: str, gpu: str
) -> None:
    assert job_gpu(asked) == gpu
    assert cards_of(job_gpu(asked)) == tuple(gpu.split(","))


@pytest.mark.parametrize(
    "asked",
    [
        "RTXPRO6000",
        "RTX_PRO_6000",
        "RTX PRO",
        "PRO 6000",
        "RTX PRO 6000 A10",
        "NVIDIA RTX PRO 6000",
        "A 10",
        "L 40 S",
        "RTX--PRO-6000",
        "-RTX-PRO-6000",
    ],
)
def test_name_that_is_no_card_with_its_spaces_as_hyphens_is_refused(asked: str) -> None:
    with pytest.raises(JobError) as refused:
        job_gpu(asked)

    assert str(refused.value).startswith(
        f"{asked!r} is not a card a job on Modal is given. Name RTX-PRO-6000, L40S or A10:"
    )


def test_card_named_once_with_spaces_and_once_with_hyphens_is_named_twice() -> None:
    with pytest.raises(JobError, match="The card RTX-PRO-6000 is named twice"):
        job_gpu("RTX PRO 6000,rtx-pro-6000")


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


@pytest.mark.parametrize(
    ("asked", "gpu"),
    [
        ("RTX-PRO-6000,L40S", "RTX-PRO-6000,L40S"),
        ("l40s, rtx-pro-6000", "L40S,RTX-PRO-6000"),
        ("rtx-pro-6000,l40s,a10", "RTX-PRO-6000,L40S,A10"),
        ("A10 , L40S", "A10,L40S"),
    ],
)
def test_cards_that_are_named_together_are_the_cards_of_the_job_in_that_order(
    asked: str, gpu: str
) -> None:
    assert job_gpu(asked) == gpu
    assert job_gpu(gpu) == gpu


def test_cards_of_a_job_are_read_from_its_gpu_in_the_order_it_names_them() -> None:
    assert cards_of(None) == ()
    assert cards_of("L40S") == ("L40S",)
    assert cards_of("L40S,RTX-PRO-6000") == ("L40S", "RTX-PRO-6000")
    assert cards_of(job_gpu(True)) == ("RTX-PRO-6000",)
    assert IN_ORDER == "RTX-PRO-6000,L40S,A10"
    assert cards_of(IN_ORDER) == OFFERED_GPUS


@pytest.mark.parametrize(
    "asked", ["L40S,H100", "RTX-PRO-6000,,L40S", "L40S,", "A10;L40S"]
)
def test_card_that_is_not_offered_among_the_cards_named_is_refused(asked: str) -> None:
    with pytest.raises(JobError, match="is not a card a job on Modal is given"):
        job_gpu(asked)


def test_card_that_is_named_twice_is_refused_with_how_cards_are_named() -> None:
    with pytest.raises(JobError) as refused:
        job_gpu("L40S,RTX-PRO-6000,l40s")

    assert str(refused.value) == (
        "The card L40S is named twice. Name each card once, in the order the job "
        "is to ask for them, as RTX-PRO-6000,L40S,A10."
    )


def test_sentence_names_one_card_as_the_gpu_and_several_as_the_gpus() -> None:
    assert in_words(["A10"]) == "the GPU A10"
    assert in_words(["RTX-PRO-6000", "L40S"]) == "the GPUs RTX-PRO-6000 and L40S"
    assert in_words(["RTX-PRO-6000", "L40S", "A10"]) == (
        "the GPUs RTX-PRO-6000, L40S and A10"
    )


def test_chunk_waits_a_minute_for_its_card_before_it_is_called_with_the_next() -> None:
    came_when_modal_had_the_card = [15, 23, 46, 48]
    came_when_modal_was_short_of_it = [164, 4 * 60, 18 * 60]

    assert max(came_when_modal_had_the_card) < NEXT_CARD_SECONDS == 60
    assert min(came_when_modal_was_short_of_it) > NEXT_CARD_SECONDS
