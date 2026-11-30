"""The cards a job on Modal can be given, and what a submit means by a GPU.

Three cards are offered: those with ray-tracing hardware that a render was
measured on. Measured on Modal on 30 November 2026, the same frame of a Cycles
scene at 2048 by 1536 with OptiX, on one container for each card:

| Card         | Path tracing | Kernels, first time | The card for the frame |
| ------------ | ------------ | ------------------- | ---------------------- |
| RTX-PRO-6000 | 27.6 s       | 81 s                | $0.023                 |
| L40S         | 37.9 s       | 67 s                | $0.021                 |
| B200         | 75.6 s       | 503 s               | $0.131                 |
| H100         | 79.4 s       | 308 s               | $0.087                 |
| H200         | 79.4 s       | 327 s               | $0.100                 |

- **The RTX PRO 6000 is the fastest, so it is the card of a submit that names
  none.** Modal did not always have one: a job that asked for ten got seven,
  each after 4 to 18 minutes, and an hour later none came within 75 seconds.
- **The L40S takes 1.4 times as long and costs a tenth less a frame.** Modal
  had one within 10 seconds, and an hour later after 5 minutes 50 seconds.
- **The A10 is the card Modal had at once when the other two took minutes.**
  Ten came within 14 seconds, and a job of `berd` on them rendered that scene
  at 4096 by 3072 and 250 samples with OptiX: 102 seconds a frame, and 178 to
  234 for the first frame of a worker, about 80 of them for its kernels. It
  was not measured on the frame of the table, and neither of the other two
  at 250 samples. Worked out from that job and one on the RTX PRO 6000 at
  other samples, it takes at least three times as long as the RTX PRO 6000
  for a frame and costs more for it, at less than half the price a second.
  It has 24 GB of memory, where the L40S has 48 and the RTX PRO 6000 96.
- **The B200, the H100 and the H200 are not offered.** They have no
  ray-tracing hardware: a frame took 2.7 to 2.9 times as long as on the
  RTX PRO 6000 and cost 4 to 6 times as much, and their kernels compiled for
  5 to 8 minutes. They were to be had as the A10 was, at three to six times
  its price for a second.
- **No other card of Modal rendered anything,** so none is offered. The T4 and
  the L4 came within seconds too.
"""

from berd.core.job import JobError

OFFERED_GPUS = ("RTX-PRO-6000", "L40S", "A10")
DEFAULT_GPU = "RTX-PRO-6000"


def offered() -> str:
    *others, last = OFFERED_GPUS
    return f"{', '.join(others)} or {last}"


def not_offered(card: str) -> JobError:
    return JobError(
        f"{card!r} is not a card a job on Modal is given. Name {offered()}: those "
        "are the cards a render was measured on that have ray-tracing hardware. "
        f"A GPU that is asked for without a name is the {DEFAULT_GPU}."
    )


def job_gpu(asked: bool | str | None) -> str | None:
    """The card a submit asks for a job: none, the one it names, or the default.

    A name is taken in any case of its letters.
    """
    if not asked:
        return None
    if asked is True:
        return DEFAULT_GPU
    for card in OFFERED_GPUS:
        if asked.strip().upper() == card:
            return card
    raise not_offered(asked)
