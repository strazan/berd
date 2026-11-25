import json
from collections.abc import Callable
from contextlib import AbstractContextManager

import pytest

from blendercloud.core.live_blender import (
    DEFAULT_PORT,
    PORT_VARIABLE,
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)

OK = b'{"status": "ok", "result": {}}\0'

AddonAnswering = Callable[
    [bytes | None], AbstractContextManager[tuple[int, list[bytes]]]
]


def test_run_returns_what_the_code_leaves_in_result(
    live_blender: LiveBlender, blender_version: str
) -> None:
    result = live_blender.run(
        "import bpy\n"
        "result = {'version': list(bpy.app.version), 'background': bpy.app.background}"
    )

    assert result == {
        "version": [int(part) for part in blender_version.split(".")],
        "background": True,
    }


def test_blender_keeps_its_state_between_runs(live_blender: LiveBlender) -> None:
    live_blender.run("import bpy\nbpy.context.scene['seen'] = 7")

    result = live_blender.run(
        "import bpy\nresult = {'seen': bpy.context.scene.pop('seen')}"
    )

    assert result == {"seen": 7}


def test_code_that_fails_raises_the_error_blender_reports(
    live_blender: LiveBlender,
) -> None:
    with pytest.raises(BlenderError) as raised:
        live_blender.run("result = {'ratio': 1 / 0}")

    assert str(raised.value) == "ZeroDivisionError: division by zero"
    [traceback] = raised.value.__notes__
    assert traceback.startswith("Traceback (most recent call last):")
    assert 'File "<string>", line 1, in <module>' in traceback


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("Client timed out", "Client timed out"),
        (
            "Traceback (most recent call last):\n"
            '  File "<string>", line 9, in <module>\n'
            '  File "/blender/ops.py", line 106, in __call__\n'
            "    ret = _op_call(self.idname_py(), kw)\n"
            "RuntimeError: Error: Cannot render, no camera\n\n",
            "RuntimeError: Error: Cannot render, no camera",
        ),
        (
            "Traceback (most recent call last):\n"
            '  File "<string>", line 1, in <module>\n'
            "ValueError: first line\nsecond line\n",
            "ValueError: first line\nsecond line",
        ),
    ],
)
def test_error_is_what_follows_the_frames_of_the_traceback(
    addon_answering: AddonAnswering, message: str, error: str
) -> None:
    answer = json.dumps({"status": "error", "message": message}).encode() + b"\0"

    with addon_answering(answer) as (port, _), pytest.raises(BlenderError) as raised:
        LiveBlender(port=port).run("result = {}")

    assert str(raised.value) == error
    assert raised.value.__notes__ == [message]


def test_request_is_one_execute_message_that_ends_with_a_null_byte(
    addon_answering: AddonAnswering,
) -> None:
    with addon_answering(OK) as (port, requests):
        result = LiveBlender(port=port).run("result = {}")

    assert result == {}
    [request] = requests
    assert request.endswith(b"\0")
    assert json.loads(request[:-1]) == {
        "type": "execute",
        "code": "result = {}",
        "strict_json": True,
    }


def test_closed_port_is_reported_as_no_blender_listening(unused_port: int) -> None:
    with pytest.raises(BlenderUnreachableError) as raised:
        LiveBlender(port=unused_port).run("result = {}")

    assert f"No Blender is listening on 127.0.0.1:{unused_port}" in str(raised.value)
    assert PORT_VARIABLE in str(raised.value)


def test_blender_that_stays_silent_is_reported_after_the_timeout(
    addon_answering: AddonAnswering,
) -> None:
    with (
        addon_answering(None) as (port, _),
        pytest.raises(BlenderUnreachableError, match=r"within 0\.2 seconds"),
    ):
        LiveBlender(port=port, timeout=0.2).run("result = {}")


@pytest.mark.parametrize("answer", [b"", b'{"status": "ok", "resu', b"not JSON\0"])
def test_answer_that_is_cut_short_is_reported(
    addon_answering: AddonAnswering, answer: bytes
) -> None:
    with (
        addon_answering(answer) as (port, _),
        pytest.raises(BlenderUnreachableError, match="without a complete answer"),
    ):
        LiveBlender(port=port).run("result = {}")


@pytest.mark.parametrize(
    "answer",
    [b'{"jsonrpc": "2.0"}\0', b'{"status": "ok"}\0', b'{"status": "error"}\0'],
)
def test_answer_of_another_service_is_reported(
    addon_answering: AddonAnswering, answer: bytes
) -> None:
    with (
        addon_answering(answer) as (port, _),
        pytest.raises(BlenderUnreachableError, match="did not answer like"),
    ):
        LiveBlender(port=port).run("result = {}")


def test_port_is_the_default_of_the_add_on_unless_the_environment_names_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(PORT_VARIABLE, raising=False)
    assert LiveBlender.from_environment().port == DEFAULT_PORT == 9876

    monkeypatch.setenv(PORT_VARIABLE, "19876")
    assert LiveBlender.from_environment().port == 19876


@pytest.mark.parametrize("port", ["", "blender", "0", "65536", "-1", "98.76"])
def test_port_in_the_environment_must_be_a_port_number(
    monkeypatch: pytest.MonkeyPatch, port: str
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, port)

    with pytest.raises(ValueError, match=PORT_VARIABLE):
        LiveBlender.from_environment()
