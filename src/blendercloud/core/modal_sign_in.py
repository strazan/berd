import modal
from modal.config import config

HOW_TO_GIVE_ONE = (
    "`bcloud setup` in a terminal signs in to Modal with the browser. An agent sets "
    "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET and runs `bcloud setup --store-token`, "
    "which stores the token in Modal's config; an AI client that is running then "
    "has to start its server again."
)
NO_TOKEN = (
    "No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not both "
    "set in the environment bcloud was started with, and Modal's config holds none. "
    f"{HOW_TO_GIVE_ONE}"
)
TOKEN_REFUSED = f"Modal refuses the Modal token bcloud found. {HOW_TO_GIVE_ONE}"
REFUSED_IN_A_CONTAINER = "Modal did not accept the request."


def token_found() -> bool:
    return bool(config.get("token_id") and config.get("token_secret"))


def not_signed_in(error: BaseException) -> str:
    if modal.is_local() and not token_found():
        return NO_TOKEN
    refused = TOKEN_REFUSED if modal.is_local() else REFUSED_IN_A_CONTAINER
    said = " ".join(str(error).split()) or type(error).__name__
    return f"{refused} Modal said: {said}"
