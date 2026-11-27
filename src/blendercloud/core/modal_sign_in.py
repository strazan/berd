import os

import modal
from modal.config import config

VARIABLES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
HOW_TO_GIVE_ONE = (
    "`bcloud setup` in a terminal signs in to Modal with the browser. An agent sets "
    "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET and runs `bcloud setup --store-token`, "
    "which stores the token in Modal's config; an AI client that is running then "
    "has to start its server again."
)
NONE_FOUND = (
    "No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not both "
    "set in the environment bcloud was started with, and Modal's config holds none."
)
NO_TOKEN = f"{NONE_FOUND} {HOW_TO_GIVE_ONE}"
TOKEN_REFUSED = f"Modal refuses the Modal token bcloud found. {HOW_TO_GIVE_ONE}"
REFUSED_IN_A_CONTAINER = "Modal did not accept the request."


def token_found() -> bool:
    return bool(config.get("token_id") and config.get("token_secret"))


def only_one_is_set() -> str | None:
    there = [name for name in VARIABLES if os.environ.get(name)]
    if len(there) != 1:
        return None
    [missing] = [name for name in VARIABLES if name not in there]
    return (
        f"No Modal token was found: {there[0]} is set in the environment bcloud was "
        f"started with and {missing} is not, and Modal's config holds none."
    )


def no_token() -> str:
    return f"{only_one_is_set() or NONE_FOUND} {HOW_TO_GIVE_ONE}"


def not_signed_in(error: BaseException) -> str:
    if modal.is_local() and not token_found():
        return no_token()
    refused = TOKEN_REFUSED if modal.is_local() else REFUSED_IN_A_CONTAINER
    said = " ".join(str(error).split()) or type(error).__name__
    return f"{refused} Modal said: {said}"
