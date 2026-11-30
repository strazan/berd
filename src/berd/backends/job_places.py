"""The places a job has for the chunks that are out, and the chunks it calls ahead of their turn."""

from collections.abc import Sequence
from dataclasses import dataclass, field

FIRST_WAY = 0


@dataclass(frozen=True)
class ChunksOut:
    """The chunks that are out, by what the job process knows of each.

    A worker has a chunk when it wrote that it started on one of its calls.
    A chunk no worker has waits: for a later card when it is called with one,
    else for the first card alone. `first_card_waits` counts the chunks whose
    call with the first card no worker has taken, whatever else they are out
    with.
    """

    at_work_on_the_first: int = 0
    at_work_on_a_later: int = 0
    wait_for_a_later: int = 0
    wait_for_the_first_alone: int = 0
    first_card_waits: int = 0

    @property
    def have_a_place(self) -> int:
        """The chunks that hold a place: a worker has them, or a later card was asked for them."""
        return (
            self.at_work_on_the_first + self.at_work_on_a_later + self.wait_for_a_later
        )

    @property
    def on_a_later_card(self) -> int:
        return self.at_work_on_a_later + self.wait_for_a_later


@dataclass(frozen=True)
class GoesOut:
    """How the next chunk goes out: on which way, and whether ahead of its turn.

    A chunk that goes out ahead takes no place: it is called with the first
    card alone, for a container of that card that comes, and no worker has it.
    """

    way: int = FIRST_WAY
    ahead: bool = False


@dataclass(frozen=True)
class HasAChunk:
    """A worker that has a chunk: the way it was asked for, and the seconds since it was seen to start."""

    chunk: object
    way: int
    seconds: float


@dataclass
class PlacesOfAJob:
    """The places of a job: one for each worker it may have at one time.

    A chunk that goes out takes a place, and leaves it when it has ended or is
    taken from its worker. The worker it had is free then, so the chunk that
    takes the place goes out on the way that worker was asked for: `left` has
    the way of each place a chunk left, in the order they were left. A place
    no chunk has had goes out on the first way.
    """

    workers: int
    left: list[int] = field(default_factory=list)

    def is_left(self, way: int) -> None:
        """A chunk that was out on this way has left its place."""
        self.left.append(way)

    def way_of_the_next_chunk(self) -> int:
        """The way the next chunk goes out on: that of the place left longest ago, else the first."""
        return self.left.pop(0) if self.left else FIRST_WAY

    def for_chunks(self, one_alone: bool = False) -> int:
        """How many chunks may be out: one for each worker, or one while the job goes on with one worker alone."""
        return 1 if one_alone else self.workers

    def free(self, out: ChunksOut) -> int:
        """The places no chunk holds."""
        return max(0, self.workers - out.have_a_place)

    def next_chunks(self, out: ChunksOut) -> list[GoesOut]:
        """The chunks to hand out now, for a job that calls a chunk with several cards.

        - A free place that a worker on a later card left gets a chunk with
          that card alone: its worker is free and takes it at once.
        - Every other free place, and every chunk that is out on a later card,
          has a call that waits for the first card: a container of that card
          that comes finds one. Where fewer wait, chunks go out with the first
          card. One that finds no place free goes out ahead of its turn.

        A place that was left and is free no more is forgotten: a worker of
        the first card has taken it. Asked again before a chunk has gone out,
        this gives the same chunks.
        """
        free = self.free(out)
        self.left = [way for way in self.left if way != FIRST_WAY][:free]
        for_the_first = free - len(self.left)
        wanted = out.on_a_later_card + len(self.left) + for_the_first
        more = max(0, wanted - out.first_card_waits)
        with_a_place = min(more, max(0, for_the_first - out.wait_for_the_first_alone))
        return [
            *(GoesOut(way) for way in self.left),
            *(GoesOut() for _ in range(with_a_place)),
            *(GoesOut(ahead=True) for _ in range(more - with_a_place)),
        ]

    def to_end(self, workers: Sequence[HasAChunk]) -> list[HasAChunk]:
        """The workers to end when more have a chunk than the job has places.

        Those on the latest way, and of them the ones that started last: they
        have lost least. No worker on the first way is ended: the job waits
        for a card that came and is not to lose it.
        """
        over = len(workers) - self.workers
        on_a_later = [worker for worker in workers if worker.way != FIRST_WAY]
        if over <= 0:
            return []
        return sorted(on_a_later, key=lambda has: (-has.way, has.seconds))[:over]

    def with_room[Waits](
        self, out: ChunksOut, wait_to_go_on: Sequence[Waits]
    ) -> tuple[list[Waits], list[Waits]]:
        """Of the chunks that are to take a place, those a place is free for, and the others.

        They wait for the first card alone and are due to go on to the next:
        each that goes on holds a place from then on. In their order.
        """
        free = self.free(out)
        return list(wait_to_go_on[:free]), list(wait_to_go_on[free:])

    def is_taken(self, by: GoesOut) -> None:
        """A chunk has gone out as `next_chunks` said: the place it took was left no more."""
        if by.way in self.left:
            self.left.remove(by.way)
