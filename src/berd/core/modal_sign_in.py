import os

import modal
from modal.config import config

VARIABLES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
PROFILE_VARIABLE = "MODAL_PROFILE"
SETTINGS = ("token_id", "token_secret")
HOW_TO_GIVE_ONE = (
    "`berd setup` in a terminal signs in to Modal with the browser. An agent sets "
    "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET and runs `berd setup --store-token`, "
    "which stores the token in Modal's config; an AI client that is running then "
    "has to start its server again."
)
NONE_FOUND = (
    "No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not both "
    "set in the environment berd was started with, and Modal's config holds none."
)
NO_TOKEN = f"{NONE_FOUND} {HOW_TO_GIVE_ONE}"
ONE_IS_EMPTY = (
    "No Modal token was found: {name} is set in the environment berd was started "
    "with and is empty{hidden}. Give {name} a value, or unset it; `berd setup` "
    "then says whether Modal is set up."
)
BOTH_ARE_EMPTY = (
    "No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are set in the "
    "environment berd was started with and are empty{hidden}. Give them values, or "
    "unset them; `berd setup` then says whether Modal is set up."
)
HIDES_THE_CONFIG = ", which hides the token in Modal's config"
THEN_AGAIN = "An AI client that is running then has to start its server again."
TOKEN_REFUSED = f"Modal refuses the Modal token berd found. {HOW_TO_GIVE_ONE}"
REFUSED_IN_A_CONTAINER = "Modal did not accept the request."


def token_found() -> bool:
    return bool(config.get("token_id") and config.get("token_secret"))


def token_found_after_a_sign_in() -> bool:
    modal.config._user_config = modal.config._read_user_config()
    modal.config._profile = (
        os.environ.get(PROFILE_VARIABLE) or modal.config._config_active_profile()
    )
    return token_found()


def in_the_config() -> bool:
    return all(config.get(setting, use_env=False) for setting in SETTINGS)


def empty(names: list[str]) -> str:
    hidden = HIDES_THE_CONFIG if in_the_config() else ""
    if len(names) == 1:
        return ONE_IS_EMPTY.format(name=names[0], hidden=hidden)
    return BOTH_ARE_EMPTY.format(hidden=hidden)


def variables_in_the_way() -> str | None:
    without_a_value = [name for name in VARIABLES if os.environ.get(name) == ""]
    if without_a_value:
        return empty(without_a_value)
    there = [name for name in VARIABLES if name in os.environ]
    if len(there) != 1:
        return None
    [missing] = [name for name in VARIABLES if name not in there]
    return (
        f"No Modal token was found: {there[0]} is set in the environment berd was "
        f"started with and {missing} is not, and Modal's config holds none. Set "
        f"{missing} as well and run `berd setup --store-token`, or unset {there[0]} "
        "and run `berd setup` in a terminal to sign in to Modal with the browser."
    )


def no_token() -> str:
    in_the_way = variables_in_the_way()
    return f"{in_the_way} {THEN_AGAIN}" if in_the_way else NO_TOKEN


def not_signed_in(error: BaseException) -> str:
    if modal.is_local() and not token_found():
        return no_token()
    refused = TOKEN_REFUSED if modal.is_local() else REFUSED_IN_A_CONTAINER
    said = " ".join(str(error).split()) or type(error).__name__
    return f"{refused} Modal said: {said}"
