from collections.abc import Callable, Mapping

from blendercloud.backends.modal_expiry import STORAGES
from blendercloud.backends.modal_sweep import REGISTER
from blendercloud.core.modal_storage import LINKS_APP

APP_TAG = "blendercloud-app"


class UnnamedAppError(Exception):
    pass


def registers_of(app_name: str) -> tuple[str, str]:
    """The register of the jobs and the register of the storages of an app."""
    if app_name == LINKS_APP:
        return REGISTER, STORAGES
    return f"{app_name}-jobs", f"{app_name}-storages"


def named_by(stamp: Mapping[str, str]) -> str:
    name = stamp.get(APP_TAG)
    if not name:
        raise UnnamedAppError(
            "This app on Modal has no stamp that names it, so it cannot tell which "
            "registers are its own, and it left every register alone. Deploy the "
            "app again: bcloud deploy"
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
