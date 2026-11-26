import contextlib
import io
import json
from typing import Any

import pytest

from blendercloud.core.wire_formats import ANSWER_MARKER, COMMUNITY, OFFICIAL

PRINTED_ANSWER = f'\n{ANSWER_MARKER}{{"status": "ok", "result": {{"n": 1}}}}\n'


def community_addon(request: bytes) -> bytes:
    command = json.loads(request)
    assert command["type"] == "execute_code"
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        exec(command["params"]["code"], {})
    result = {"executed": True, "result": printed.getvalue()}
    return json.dumps({"status": "success", "result": result}).encode()


def community_answer_to(code: str) -> Any:
    return COMMUNITY.answer(community_addon(COMMUNITY.request(code)))


def printed_by_the_addon(printed: object) -> bytes:
    result = {"executed": True, "result": printed}
    return json.dumps({"status": "success", "result": result}).encode()


def test_official_request_is_an_execute_message_that_ends_with_a_null_byte() -> None:
    request = OFFICIAL.request("result = {}")

    assert request.endswith(b"\0")
    assert json.loads(request[:-1]) == {
        "type": "execute",
        "code": "result = {}",
        "strict_json": True,
    }


def test_official_answer_is_complete_at_the_null_byte() -> None:
    answer = b'{"status": "ok", "result": {"n": 1}}'

    assert OFFICIAL.answer(answer) is None
    assert OFFICIAL.answer(answer + b"\0") == {"status": "ok", "result": {"n": 1}}


def test_official_answer_that_is_not_json_is_refused() -> None:
    with pytest.raises(ValueError, match="Expecting value"):
        OFFICIAL.answer(b"HTTP/1.1 400 Bad Request\0")


def test_community_request_is_an_execute_code_message_with_no_terminator() -> None:
    request = json.loads(COMMUNITY.request("result = {}"))

    assert request.keys() == {"type", "params"}
    assert request["type"] == "execute_code"
    assert request["params"].keys() == {"code"}


@pytest.mark.parametrize(
    ("code", "result"),
    [
        ("", {}),
        ("result = {'n': 1}", {"n": 1}),
        ("result['text'] = 'å\\n\\0'", {"text": "å\n\0"}),
        ("print('before')\nresult = {'n': 1}\nprint('after')", {"n": 1}),
        (f"print({PRINTED_ANSWER!r})\nresult = {{'n': 2}}", {"n": 2}),
        (f"result = {{'text': {PRINTED_ANSWER!r}}}", {"text": PRINTED_ANSWER}),
        (f"result = {{'text': {ANSWER_MARKER!r}}}", {"text": ANSWER_MARKER}),
    ],
)
def test_community_addon_prints_what_the_code_leaves_in_result(
    code: str, result: dict[str, Any]
) -> None:
    assert community_answer_to(code) == {"status": "ok", "result": result}


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("result = {'ratio': 1 / 0}", "ZeroDivisionError: division by zero"),
        ("result = [1]", "TypeError: `result` must be a dict, not list."),
        ("result = {'o': object()}", "is not JSON serializable"),
        ("def broken(:", "SyntaxError: invalid syntax"),
    ],
)
def test_community_addon_prints_the_traceback_of_code_that_fails(
    code: str, error: str
) -> None:
    answer = community_answer_to(code)

    assert answer.keys() == {"status", "message"}
    assert answer["status"] == "error"
    assert answer["message"].startswith("Traceback (most recent call last):")
    assert answer["message"].rstrip().endswith(error)


def test_community_answer_is_complete_when_it_is_whole_json() -> None:
    answer = printed_by_the_addon(PRINTED_ANSWER)

    for length in range(len(answer)):
        assert COMMUNITY.answer(answer[:length]) is None
    assert COMMUNITY.answer(answer) == {"status": "ok", "result": {"n": 1}}


@pytest.mark.parametrize(
    "printed",
    [
        f"Queued command: ping{PRINTED_ANSWER}Client handler started\n",
        f"Client handler{PRINTED_ANSWER}",
    ],
)
def test_community_answer_is_found_among_what_other_threads_print(
    printed: str,
) -> None:
    answer = COMMUNITY.answer(printed_by_the_addon(printed))

    assert answer == {"status": "ok", "result": {"n": 1}}


def test_community_answer_passes_on_an_error_of_the_addon_itself() -> None:
    error = {"status": "error", "message": "Unknown command type: execute_code"}

    assert COMMUNITY.answer(json.dumps(error).encode()) == error


@pytest.mark.parametrize(
    "answer",
    [
        b"[1]",
        b'"success"',
        b'{"jsonrpc": "2.0"}',
        b'{"status": "success", "result": {"pong": true}}',
        b'{"status": "success", "result": {"executed": true}}',
        printed_by_the_addon(None),
        printed_by_the_addon("printed, but not by run_and_print\n"),
        printed_by_the_addon('{"status": "ok", "result": {}}\n'),
        printed_by_the_addon(f"\n{ANSWER_MARKER}not JSON\n"),
    ],
)
def test_community_answer_without_what_run_and_print_prints_is_refused(
    answer: bytes,
) -> None:
    with pytest.raises(ValueError):
        COMMUNITY.answer(answer)
