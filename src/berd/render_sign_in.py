import os
import sys
from collections.abc import Callable

from berd import setup
from berd.core.modal_sign_in import (
    NONE_FOUND,
    token_found,
    token_found_after_a_sign_in,
    variables_in_the_way,
)
from berd.core.storage_setting import MODAL_VOLUME, STORAGE_VARIABLE
from berd.operations import OperationError

A_GPU_IS_ON_MODAL = "a job with a GPU renders on Modal"
THE_STORAGE_IS_ON_MODAL = "the storage is a Modal Volume"
SIGNING_IN = (
    "This machine has no Modal token, and {why}. Signing in to Modal in the "
    "browser: the render goes on once that is done."
)
SIGNED_IN = "Signed in to Modal."
NOT_SIGNED_IN = (
    "The sign-in to Modal did not end with a token, so nothing was saved and "
    "nothing renders. The same command signs in again."
)
RENDER = "berd render"
SIGNS_IN_BY_ITSELF = (
    "At a terminal, `{command}` signs in to Modal with the browser by itself"
)
NO_TERMINAL = (
    f"{NONE_FOUND} This command needs one, because {{why}}. {SIGNS_IN_BY_ITSELF}. "
    "Where there is no terminal, set MODAL_TOKEN_ID and MODAL_TOKEN_SECRET."
)
RENDERS_HERE_WITHOUT_A_GPU = (
    " Without --gpu and without a token, the scene renders on this machine."
)

Say = Callable[[str], object]


def at_a_terminal() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def why_it_renders_on_modal(storage: str | None, gpu: str | None) -> str | None:
    setting = storage or os.environ.get(STORAGE_VARIABLE)
    if setting:
        return THE_STORAGE_IS_ON_MODAL if setting.startswith(MODAL_VOLUME) else None
    return A_GPU_IS_ON_MODAL if gpu else None


def why_to_sign_in(storage: str | None, gpu: str | None) -> str | None:
    why = why_it_renders_on_modal(storage, gpu)
    if why is None:
        return None
    without_a_gpu = RENDERS_HERE_WITHOUT_A_GPU if why == A_GPU_IS_ON_MODAL else ""
    return why if is_to_sign_in(why, RENDER, without_a_gpu) else None


def is_to_sign_in(why: str, command: str, renders_here: str = "") -> bool:
    """Whether a command that renders on Modal signs in first: no token, and a terminal.

    Without a terminal it is an error. `why` says in its line why the command
    renders on Modal, `command` is the command the line names, and
    `renders_here` is added to it: how the command renders without a token.
    """
    if token_found():
        return False
    in_the_way = variables_in_the_way()
    by_itself = SIGNS_IN_BY_ITSELF.format(command=command)
    if in_the_way:
        raise OperationError(
            f"{in_the_way} {by_itself}, once no such variable is in the way."
        )
    if not at_a_terminal():
        raise OperationError(
            NO_TERMINAL.format(why=why, command=command) + renders_here
        )
    return True


def sign_in(why: str, say: Say) -> None:
    say(SIGNING_IN.format(why=why))
    if not setup.sign_in(sys.stderr) or not token_found_after_a_sign_in():
        raise OperationError(NOT_SIGNED_IN)
    say(SIGNED_IN)
