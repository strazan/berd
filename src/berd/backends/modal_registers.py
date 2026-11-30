from collections.abc import Callable, Mapping

from berd.backends.modal_expiry import STORAGES
from berd.backends.modal_sweep import REGISTER
from berd.core.modal_storage import LINKS_APP

APP_TAG = "berd-app"


class UnnamedAppError(Exception):
    pass


def registers_of(app_name: str) -> tuple[str, str]:
    """The register of the jobs and the register of the storages of an app."""
    if app_name == LINKS_APP:
        return REGISTER, STORAGES
    return f"{app_name}-jobs", f"{app_name}-storages"


def counts_of(app_name: str) -> str:
    """The Dict an app keeps what its running jobs have cost in, for a job process that starts again."""
    return f"{app_name}-counts"


def named_by(stamp: Mapping[str, str]) -> str:
    name = stamp.get(APP_TAG)
    if not name:
        raise UnnamedAppError(
            "This app on Modal has no stamp that names it, so it cannot tell which "
            "registers are its own, and it left every register alone. Deploy the "
            "app again: berd deploy"
        )
    return name


def registers_for(
    register: str | None,
    storages: str | None,
    of_this_app: Callable[[], tuple[str, str]],
) -> tuple[str, str]:
    if register is not None and storages is not None:
        return register, storages
    own_register, own_storages = of_this_app()
    return register or own_register, storages or own_storages
