import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import modal
from modal.config import config, user_config_path
from modal.exception import AuthError
from modal.token_flow import _set_token

from blendercloud.ai_clients import backed_up
from blendercloud.core.modal_sign_in import VARIABLES
from blendercloud.core.storage_setting import modal_token_found

SETTINGS = ("token_id", "token_secret")
ANSWER_SECONDS = 20
LEFT_OUT = "<left out>"
KEPT = "kept"
STORE = "store"
NOT_KEPT = "none"
SAME = "same"
OTHER = "other"


def where_it_is() -> tuple[str, bool]:
    in_environment = [name for name in VARIABLES if name in os.environ]
    if len(in_environment) == len(VARIABLES):
        return f"the environment ({' and '.join(VARIABLES)})", True
    in_config = f"Modal's config {user_config_path}"
    if in_environment:
        return f"{in_environment[0]} of the environment and {in_config}", True
    return in_config, False


def without_the_token(text: str) -> str:
    for setting in SETTINGS:
        for value in (config.get(setting), config.get(setting, use_env=False)):
            if value:
                text = text.replace(value, LEFT_OUT)
    return text


async def ask_modal() -> None:
    client = await modal.Client.from_env.aio()
    await client.hello.aio()


def asked() -> tuple[bool | None, str | None]:
    try:
        asyncio.run(asyncio.wait_for(ask_modal(), ANSWER_SECONDS))
    except AuthError as error:
        return False, without_the_token(str(error))
    except TimeoutError:
        return None, f"No answer within {ANSWER_SECONDS} seconds."
    except Exception as error:
        return None, without_the_token(str(error))
    return True, None


def state() -> dict[str, Any]:
    if not modal_token_found():
        return {"where": None, "from_environment": False}
    where, from_environment = where_it_is()
    accepted, problem = asked()
    return {
        "where": where,
        "from_environment": from_environment,
        "accepted": accepted,
        "problem": problem,
    }


def in_config() -> str:
    kept = [config.get(setting, use_env=False) for setting in SETTINGS]
    if not all(kept):
        return NOT_KEPT
    return SAME if kept == [config.get(setting) for setting in SETTINGS] else OTHER


def kept() -> dict[str, Any]:
    return {"in_config": in_config(), "path": str(user_config_path)}


def store() -> dict[str, Any]:
    path = Path(user_config_path)
    result = {"path": str(path), "changed": False, "backup": None, "problem": None}
    token = [os.environ.get(name) for name in VARIABLES]
    if not all(token):
        return result | {"problem": f"{' and '.join(VARIABLES)} are not both set."}
    if in_config() == SAME:
        return result
    accepted, problem = asked()
    if accepted is not True:
        return result | {"problem": problem}
    created = not path.exists()
    try:
        if created:
            path.touch(mode=0o600)
        else:
            result["backup"] = str(backed_up(path))
        asyncio.run(asyncio.wait_for(_set_token(*token), ANSWER_SECONDS))
    except Exception as error:
        if created and path.exists() and not path.stat().st_size:
            path.unlink()
        said = without_the_token(str(error)) or type(error).__name__
        return result | {"problem": said}
    return result | {"changed": True}


ANSWERS = {KEPT: kept, STORE: store}


def main(arguments: Sequence[str] | None = None) -> None:
    asked_for = sys.argv[1:] if arguments is None else arguments
    answer = ANSWERS[asked_for[0]] if asked_for else state
    print(json.dumps(answer()))


if __name__ == "__main__":
    main()
