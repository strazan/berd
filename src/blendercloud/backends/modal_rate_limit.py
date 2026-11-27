import sys
import time
from collections.abc import Callable

from modal.exception import ResourceExhaustedError

RATE_LIMIT = "rate limit"
WAITS_FOR_THE_RATE_LIMIT = (10.0, 20.0, 30.0)


def made_too_fast(error: ResourceExhaustedError) -> bool:
    return RATE_LIMIT in str(error).lower()


def tell_on_stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def wait_a_while(seconds: float) -> None:
    time.sleep(seconds)


def trying_again_when_made_too_fast[Answer](
    make: Callable[[], Answer],
    pause: Callable[[float], object] | None = None,
    tell: Callable[[str], object] | None = None,
) -> Answer:
    pause, tell = pause or wait_a_while, tell or tell_on_stderr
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
