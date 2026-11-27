import contextlib
import logging
import threading
import time
from collections.abc import Callable

SHUTDOWN_WITH_WORK_LEFT = "unhandled exception during asyncio.run() shutdown"
UNDER_A_LIMIT = threading.local()


class TookTooLongError(Exception):
    pass


class NotAboutWorkLeftBehind(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return SHUTDOWN_WITH_WORK_LEFT not in record.getMessage()


NOT_ABOUT_WORK_LEFT_BEHIND = NotAboutWorkLeftBehind()


class Moving:
    def __init__(self) -> None:
        self.moved_at = time.monotonic()

    def __call__(self, *_: object, **__: object) -> None:
        self.moved_at = time.monotonic()


def within[Result](
    seconds: float,
    work: Callable[[], Result],
    late: Callable[[Result], object] | None = None,
    moving: Moving | None = None,
) -> Result:
    if getattr(UNDER_A_LIMIT, "is_set", False):
        return work()
    lock = threading.Lock()
    ended = threading.Event()
    outcomes: list[tuple[Result | None, BaseException | None]] = []
    left_behind: list[bool] = []
    moving = moving or Moving()
    moving()

    def run() -> None:
        UNDER_A_LIMIT.is_set = True
        try:
            outcome = (work(), None)
        except BaseException as error:
            outcome = (None, error)
        with lock:
            outcomes.append(outcome)
            nobody_waits = bool(left_behind)
        ended.set()
        if nobody_waits and late is not None and outcome[1] is None:
            with contextlib.suppress(Exception):
                late(outcome[0])

    threading.Thread(target=run, daemon=True).start()
    while (left := moving.moved_at + seconds - time.monotonic()) > 0:
        if ended.wait(left):
            break
    with lock:
        if not outcomes:
            left_behind.append(True)
    if left_behind:
        logging.getLogger("asyncio").addFilter(NOT_ABOUT_WORK_LEFT_BEHIND)
        raise TookTooLongError(f"no answer within {seconds:g} seconds")
    result, error = outcomes[0]
    if error is not None:
        raise error
    return result
