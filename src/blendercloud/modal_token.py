import asyncio
import json
import os
from typing import Any

import modal
from modal.config import config, user_config_path
from modal.exception import AuthError

from blendercloud.core.storage_setting import modal_token_found

VARIABLES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
SETTINGS = ("token_id", "token_secret")
ANSWER_SECONDS = 20
LEFT_OUT = "<left out>"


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
        text = text.replace(config.get(setting), LEFT_OUT)
    return text


async def ask_modal() -> None:
    client = await modal.Client.from_env.aio()
    await client.hello.aio()


def state() -> dict[str, Any]:
    if not modal_token_found():
        return {"where": None, "from_environment": False}
    where, from_environment = where_it_is()
    try:
        asyncio.run(asyncio.wait_for(ask_modal(), ANSWER_SECONDS))
    except AuthError as error:
        accepted, problem = False, without_the_token(str(error))
    except TimeoutError:
        accepted, problem = None, f"No answer within {ANSWER_SECONDS} seconds."
    except Exception as error:
        accepted, problem = None, without_the_token(str(error))
    else:
        accepted, problem = True, None
    return {
        "where": where,
        "from_environment": from_environment,
        "accepted": accepted,
        "problem": problem,
    }


def main() -> None:
    print(json.dumps(state()))


if __name__ == "__main__":
    main()
