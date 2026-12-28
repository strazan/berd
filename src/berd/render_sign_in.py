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


def sign_in_for_a_render(storage: str | None, gpu: str | None, say: Say) -> None:
    why = why_it_renders_on_modal(storage, gpu)
    if why is None:
        return
    without_a_gpu = RENDERS_HERE_WITHOUT_A_GPU if why == A_GPU_IS_ON_MODAL else ""
    sign_in_to_render_on_modal(why, say, RENDER, without_a_gpu)


def sign_in_to_render_on_modal(
    why: str, say: Say, command: str, renders_here: str = ""
) -> None:
    """Signs a machine without a Modal token in to Modal, for a command that renders there.

    `why` says in the lines why the command renders on Modal, `command` is
    the command they name, and `renders_here` is added where there is no
    terminal: how the command renders without a token.
    """
    if token_found():
        return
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
    say(SIGNING_IN.format(why=why))
    if not setup.sign_in(sys.stderr) or not token_found_after_a_sign_in():
        raise OperationError(NOT_SIGNED_IN)
    say(SIGNED_IN)
