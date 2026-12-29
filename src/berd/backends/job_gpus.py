"""The cards a job on Modal can be given, and what a submit means by a GPU.

Three cards are offered: those with ray-tracing hardware that a render was
measured on. Measured on Modal on 30 November 2026, the same frame of a Cycles
scene at 2048 by 1536 with OptiX, on one container for each card. The last
column is the path tracing at the card's price in `modal_prices`:

| Card         | Path tracing | Kernels, first time | The card for the frame |
| ------------ | ------------ | ------------------- | ---------------------- |
| RTX-PRO-6000 | 27.6 s       | 81 s                | $0.026                 |
| L40S         | 37.9 s       | 67 s                | $0.021                 |
| B200         | 75.6 s       | 503 s               | $0.157                 |
| H100         | 79.4 s       | 308 s               | $0.095                 |
| H200         | 79.4 s       | 327 s               | $0.110                 |

- **The RTX PRO 6000 is the fastest, so it is the card of a submit that names
  none.** Modal did not always have one: a job that asked for ten got seven,
  each after 4 to 18 minutes, and an hour later none came within 75 seconds.
- **The L40S takes 1.4 times as long and costs a fifth less a frame.** Modal
  had one within 10 seconds, and an hour later after 5 minutes 50 seconds.
- **The A10 is the card Modal had at once when the other two took minutes.**
  Ten came within 14 seconds, and a job of `berd` on them rendered that scene
  at 4096 by 3072 and 250 samples with OptiX: 102 seconds a frame, and 178 to
  234 for the first frame of a worker, about 80 of them for its kernels. It
  was not measured on the frame of the table, and neither of the other two
  at 250 samples. Worked out from that job and one on the RTX PRO 6000 at
  other samples, it takes at least three times as long as the RTX PRO 6000
  for a frame, at less than a third of the price a second, so it costs about
  as much for the frame or more.
  It has 24 GB of memory, where the L40S has 48 and the RTX PRO 6000 96.
- **The B200, the H100 and the H200 are not offered.** They have no
  ray-tracing hardware: a frame took 2.7 to 2.9 times as long as on the
  RTX PRO 6000 and cost 4 to 6 times as much, and their kernels compiled for
  5 to 8 minutes. They were to be had as the A10 was, at four to eight times
  its price for a second.
- **No other card of Modal rendered anything,** so none is offered. The T4 and
  the L4 came within seconds too.

A job can name several, in the order it is to ask for them:
`RTX-PRO-6000,L40S,A10`. Each chunk is called with the first card. One that no
container has taken after `NEXT_CARD_SECONDS` is called again with the next,
and a worker that is free takes its next chunk with the card it has. Where
more chunks wait for a card than workers have come with it, that is after
`NEXT_CARD_SOONER_SECONDS`.

- **Why the job process does this itself.** Modal takes a list of cards for a
  function where it is declared, and not for one job: `with_options`, which
  gives a job its card, takes one. Such a list did not give the next card
  when it was tried: of 40 calls, 36 waited for the first. And the job
  process has to know the card of each worker, to count what it costs and to
  tell it which kernels to take, which it knows of a call it made with one.
- **Why a minute.** A container with an RTX PRO 6000 that Modal had to give
  came within 15, 23, 46 and 48 seconds of its call in the jobs of 28 November
  2026. When Modal was short of a card, it came after 164 seconds, after 4 to
  18 minutes, or not within the minute or more it was asked for. A minute is
  past the first and before the second.
- **Why 20 seconds where the card is not coming.** A card Modal had to give
  at once came within 20 seconds of its call in the jobs of 30 November 2026:
  fifty RTX PRO 6000 after 3 to 11 seconds, 48 after 11 to 12, A10 after 4 to
  20. So when more chunks still wait for a card then than workers have come
  with it, most of them wait for a card that comes late or not at all, and a
  job of fifty workers that waited the minute for an L40S was a minute slower
  than on the next card alone. Where as many workers came as chunks wait, or
  more, those workers take the waiting chunks when their own are done, and a
  slower card would be ended before it stored a frame: such chunks wait the
  minute.
- **What the next card costs in time.** A frame on the L40S takes 1.4 times
  as long, so a chunk that waits more than four tenths of its own length for
  the faster card is done sooner on the slower one.
"""

from collections.abc import Sequence

from berd.core.job import JobError

OFFERED_GPUS = ("RTX-PRO-6000", "L40S", "A10")
DEFAULT_GPU = "RTX-PRO-6000"
BETWEEN_CARDS = ","
WITHIN_A_NAME = "-"
IN_ORDER = BETWEEN_CARDS.join(OFFERED_GPUS)
NEXT_CARD_SECONDS = 60.0
NEXT_CARD_SOONER_SECONDS = 20.0


def offered() -> str:
    *others, last = OFFERED_GPUS
    return f"{', '.join(others)} or {last}"


def with_spaces(card: str) -> str:
    return card.replace(WITHIN_A_NAME, " ")


def not_offered(card: str) -> JobError:
    return JobError(
        f"{card!r} is not a card a job on Modal is given. Name {offered()}: those "
        "are the cards a render was measured on that have ray-tracing hardware. "
        f"A GPU that is asked for without a name is the {DEFAULT_GPU}, which can "
        f"be written {with_spaces(DEFAULT_GPU)} as well."
    )


def named_twice(card: str) -> JobError:
    return JobError(
        f"The card {card} is named twice. Name each card once, in the order the "
        f"job is to ask for them, as {IN_ORDER}."
    )


def card_named(name: str) -> str:
    """The card a name stands for: in any case of its letters, with spaces for its hyphens or not."""
    as_written = WITHIN_A_NAME.join(name.upper().split())
    for card in OFFERED_GPUS:
        if as_written == card:
            return card
    raise not_offered(name)


def job_gpu(asked: bool | str | None) -> str | None:
    """What a submit asks for a job: no GPU, the cards it names, or the default.

    Cards are named in the order the job is to ask for them, with a comma
    between them. What comes back is `gpu` of the job: the names as Modal
    takes them, with a comma between them. A name is taken in any case of
    its letters, and with spaces where it has hyphens: `RTX PRO 6000` is the
    `RTX-PRO-6000`.
    """
    if not asked:
        return None
    if asked is True:
        return DEFAULT_GPU
    cards: list[str] = []
    for name in asked.split(BETWEEN_CARDS):
        card = card_named(name)
        if card in cards:
            raise named_twice(card)
        cards.append(card)
    return BETWEEN_CARDS.join(cards)


def cards_of(gpu: str | None) -> tuple[str, ...]:
    """The cards of a job in the order it asks for them, from `gpu` of its `job.json`."""
    return tuple(gpu.split(BETWEEN_CARDS)) if gpu else ()


def in_words(cards: Sequence[str]) -> str:
    """How a sentence names the cards of workers: "the GPU A10", "the GPUs … and …"."""
    *others, last = cards
    return f"the GPUs {', '.join(others)} and {last}" if others else f"the GPU {last}"
