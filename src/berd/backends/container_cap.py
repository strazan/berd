"""How many containers the workers of a job may have, once every chunk is handed out."""

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

CAPPED = (
    "every chunk is handed out, so the workers of the job may have as many "
    "containers as chunks are out, and no more"
)
NOT_CAPPED = (
    "chunks wait to be handed out again, so the workers of the job may have all "
    "their containers again"
)
CAP_NOT_SET = "the job process could not set how many containers its workers may have:"


def set_on_modal(function: Any, containers: int) -> None:
    """Has Modal run so many containers of this function at once, and no more."""
    function.autoscaler.update(max_containers=containers)


@dataclass
class CapOfAJob:
    """Lets the workers of a job have as many containers as chunks are out, and no more.

    Once every chunk of a job is handed out, the job process stops each worker
    container whose chunk has ended. Modal then starts another in its place:
    it keeps as many containers as the function may have. No call reaches that
    container, and it is billed until Modal lets it go. So from then on a
    function may have as many containers as chunks are out, and none comes in
    place of one that is stopped.

    The functions are those of one job, one for each way it asks for workers,
    in the order of the ways. A chunk that no worker took goes on to the next
    way, so a function may have a container for each chunk that is out on its
    own way and on the ways before it: a chunk that comes over finds room,
    and nothing has to be raised first. It may always have one.

    While a chunk waits to be handed out, the functions may have `most`
    containers, as they were made.

    What is out is what the job process knows from its own calls. The requests
    to Modal run `beside` the rounds. One that fails leaves the function as it
    was, and the next is made when the number changes.
    """

    most: int
    set_cap: Callable[[Any, int], object]
    beside: Callable[[Callable[[], object]], object] = lambda work: work()
    tell: Callable[[str], object] = lambda line: None
    capped: bool = False
    wanted: dict[int, int] = field(default_factory=dict, init=False)
    asked: dict[int, int] = field(default_factory=dict, init=False)
    functions: dict[int, Any] = field(default_factory=dict, init=False)
    setting: bool = field(default=False, init=False)
    lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def look(
        self, to_hand_out: int, out_on: Sequence[int], functions: Mapping[int, Any]
    ) -> None:
        """Takes how many chunks wait to be handed out, the way of each chunk that is out, and the functions of the ways."""
        capped = to_hand_out == 0
        if capped != self.capped:
            self.capped = capped
            self.tell(CAPPED if capped else NOT_CAPPED)
        with self.lock:
            self.functions = dict(functions)
            for way in self.functions:
                may_have = sum(1 for on in out_on if on <= way) if capped else self.most
                self.wanted[way] = max(1, may_have)
            to_set = not self.setting and any(
                self.wanted[way] != self.asked.get(way, self.most)
                for way in self.functions
            )
            if to_set:
                self.setting = True
        if to_set:
            self.beside(self.set)

    def set(self) -> None:
        """Asks Modal for what is wanted now, for each function it was not asked for yet."""
        while True:
            with self.lock:
                to_ask = [
                    (way, self.functions[way], wanted)
                    for way, wanted in self.wanted.items()
                    if wanted != self.asked.get(way, self.most)
                ]
                if not to_ask:
                    self.setting = False
                    return
                for way, _, wanted in to_ask:
                    self.asked[way] = wanted
            for _, function, wanted in to_ask:
                try:
                    self.set_cap(function, wanted)
                except Exception as error:
                    self.tell(f"{CAP_NOT_SET} {error!r}")
