import json
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from typing import Any

END_OF_MESSAGE = b"\0"
ANSWER_MARKER = "blendercloud-answer:"


@dataclass(frozen=True)
class WireFormat:
    request: Callable[[str], bytes]
    answer: Callable[[bytes], Any]


def official_request(code: str) -> bytes:
    request = {"type": "execute", "code": code, "strict_json": True}
    return json.dumps(request).encode() + END_OF_MESSAGE


def official_answer(received: bytes) -> Any:
    message, end, _ = received.partition(END_OF_MESSAGE)
    return json.loads(message) if end else None


def community_request(code: str) -> bytes:
    source = files("blendercloud.blender_scripts").joinpath("run_and_print.py")
    call = f"run_and_print({code!r}, {ANSWER_MARKER!r})"
    script = f"{source.read_text()}\n\n{call}\n"
    request = {"type": "execute_code", "params": {"code": script}}
    return json.dumps(request).encode()


def community_answer(received: bytes) -> Any:
    try:
        message = json.loads(received)
    except ValueError:
        return None
    try:
        if message["status"] == "error":
            return message
        printed = message["result"]["result"]
        _, marker, answer = printed.rpartition(f"\n{ANSWER_MARKER}")
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError("Not an answer of the add-on to execute_code.") from error
    if not marker:
        raise ValueError("The add-on returned no printed answer.")
    return json.loads(answer.partition("\n")[0])


OFFICIAL = WireFormat(official_request, official_answer)
COMMUNITY = WireFormat(community_request, community_answer)
WIRE_FORMATS = (OFFICIAL, COMMUNITY)
