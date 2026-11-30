"""The places a job has for the chunks that are out."""

from dataclasses import dataclass, field

FIRST_WAY = 0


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
