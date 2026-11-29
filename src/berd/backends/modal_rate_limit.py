import logging
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from modal.exception import ResourceExhaustedError

RATE_LIMIT = "rate limit"
WAITS_FOR_THE_RATE_LIMIT = (10.0, 20.0, 30.0)
LOG_OF_MODALS_CLIENT = "modal-utils"
MODAL_TRIES_AGAIN = (
    "Modal limits how fast a workspace makes apps. Waiting until it takes this one."
)


def made_too_fast(error: ResourceExhaustedError) -> bool:
    return RATE_LIMIT in str(error).lower()


def tell_on_stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def wait_a_while(seconds: float) -> None:
    time.sleep(seconds)


class ToldInOneLine(logging.Filter):
    def __init__(self, tell: Callable[[str], object]) -> None:
        super().__init__()
        self.tell = tell

    def filter(self, record: logging.LogRecord) -> bool:
        if RATE_LIMIT not in record.getMessage().lower():
            return True
        self.tell(MODAL_TRIES_AGAIN)
        return False


@contextmanager
def modals_warning_in_one_line(tell: Callable[[str], object]) -> Iterator[None]:
    log, in_one_line = logging.getLogger(LOG_OF_MODALS_CLIENT), ToldInOneLine(tell)
    log.addFilter(in_one_line)
    try:
        yield
    finally:
        log.removeFilter(in_one_line)


def trying_again_when_made_too_fast[Answer](
    make: Callable[[], Answer],
    pause: Callable[[float], object] | None = None,
    tell: Callable[[str], object] | None = None,
) -> Answer:
    pause, tell = pause or wait_a_while, tell or tell_on_stderr
    with modals_warning_in_one_line(tell):
        for wait in WAITS_FOR_THE_RATE_LIMIT:
            try:
                return make()
            except ResourceExhaustedError as error:
                if not made_too_fast(error):
                    raise
                tell(
                    f"Modal limits how fast a workspace makes apps: {error} "
                    f"Trying again in {wait:g} seconds."
                )
                pause(wait)
        return make()
