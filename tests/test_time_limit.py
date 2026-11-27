import logging
import threading
import time

import pytest

from blendercloud.backends.time_limit import (
    SHUTDOWN_WITH_WORK_LEFT,
    TookTooLongError,
    within,
)

HANG_SECONDS = 20
LATE_SECONDS = 5


class WorkFailedError(Exception):
    pass


def fails() -> None:
    raise WorkFailedError("the work failed")


def test_work_that_ends_in_time_gives_its_result_and_is_not_late() -> None:
    late = []

    assert within(HANG_SECONDS, lambda: "done", late.append) == "done"
    assert late == []


def test_work_that_fails_in_time_raises_its_own_error() -> None:
    with pytest.raises(WorkFailedError, match="the work failed"):
        within(HANG_SECONDS, fails)


def test_work_that_takes_too_long_is_left_and_its_late_result_is_handed_on() -> None:
    let_go = threading.Event()
    late = []
    arrived = threading.Event()

    def work() -> str:
        let_go.wait(HANG_SECONDS)
        return "done after all"

    def came_late(result: str) -> None:
        late.append(result)
        arrived.set()

    began = time.monotonic()
    with pytest.raises(TookTooLongError, match=r"no answer within 0\.2 seconds"):
        within(0.2, work, came_late)

    assert time.monotonic() - began < HANG_SECONDS / 2
    assert late == []
    let_go.set()
    assert arrived.wait(LATE_SECONDS)
    assert late == ["done after all"]


def test_work_that_fails_after_it_was_left_hands_nothing_on() -> None:
    let_go = threading.Event()
    ended = threading.Event()
    late = []

    def work() -> None:
        let_go.wait(HANG_SECONDS)
        try:
            fails()
        finally:
            ended.set()

    with pytest.raises(TookTooLongError):
        within(0.2, work, late.append)
    let_go.set()

    assert ended.wait(LATE_SECONDS)
    assert late == []


def test_work_that_was_left_behind_does_not_fill_the_exit_with_tracebacks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    let_go = threading.Event()
    try:
        with pytest.raises(TookTooLongError):
            within(0.2, lambda: let_go.wait(HANG_SECONDS))
    finally:
        let_go.set()
    asyncio_log = logging.getLogger("asyncio")

    with caplog.at_level(logging.ERROR, logger="asyncio"):
        asyncio_log.error(SHUTDOWN_WITH_WORK_LEFT)
        asyncio_log.error("another error of asyncio")

    assert caplog.messages == ["another error of asyncio"]
