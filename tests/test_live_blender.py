import json
import socket
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager

import pytest

from blendercloud.core.live_blender import (
    DEFAULT_PORT,
    PORT_VARIABLE,
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)
from blendercloud.core.wire_formats import COMMUNITY, OFFICIAL

OK = b'{"status": "ok", "result": {}}\0'
ADDONS = ["live_blender", "community_blender"]
SLOW = "import time\ntime.sleep(1)\nresult = {'slept': True}"

AddonAnswering = Callable[
    [bytes | None], AbstractContextManager[tuple[int, list[bytes]]]
]
Service = Callable[[Callable[[socket.socket], None]], AbstractContextManager[int]]


@pytest.fixture(params=ADDONS)
def any_blender(request: pytest.FixtureRequest) -> LiveBlender:
    return request.getfixturevalue(request.param)


def hang_up(connection: socket.socket) -> None:
    pass


def answer_like_a_web_server(connection: socket.socket) -> None:
    connection.recv(65536)
    connection.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")


def greet_like_a_shell_server(connection: socket.socket) -> None:
    connection.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")
    while connection.recv(65536):
        pass


def keep_talking(connection: socket.socket) -> None:
    while True:
        connection.sendall(b"220 ready\r\n")
        time.sleep(0.01)


def garble_the_answer_and_stay(connection: socket.socket) -> None:
    request = b""
    while chunk := connection.recv(65536):
        request += chunk
        if request.endswith(b"\0"):
            connection.sendall(OK if request == OFFICIAL.request("") else b"<ok/>\0")


def test_run_returns_what_the_code_leaves_in_result(
    any_blender: LiveBlender, blender_version: str
) -> None:
    result = any_blender.run(
        "import bpy\n"
        "print('printed, not returned')\n"
        "result = {'version': list(bpy.app.version), 'background': bpy.app.background}"
    )

    assert result == {
        "version": [int(part) for part in blender_version.split(".")],
        "background": True,
    }


def test_result_is_empty_unless_the_code_sets_it(any_blender: LiveBlender) -> None:
    assert any_blender.run("import bpy") == {}


def test_blender_keeps_its_state_between_runs(any_blender: LiveBlender) -> None:
    any_blender.run("import bpy\nbpy.context.scene['seen'] = 7")

    result = any_blender.run(
        "import bpy\nresult = {'seen': bpy.context.scene.pop('seen')}"
    )

    assert result == {"seen": 7}


def test_code_that_fails_raises_the_error_blender_reports(
    any_blender: LiveBlender,
) -> None:
    with pytest.raises(BlenderError) as raised:
        any_blender.run("result = {'ratio': 1 / 0}")

    assert str(raised.value) == "ZeroDivisionError: division by zero"
    [traceback] = raised.value.__notes__
    assert traceback.startswith("Traceback (most recent call last):")
    assert 'File "<string>", line 1, in <module>' in traceback


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("result = [1]", "must be a dict"),
        ("result = {'value': object()}", "JSON"),
    ],
)
def test_result_must_be_a_dict_that_json_can_hold(
    any_blender: LiveBlender, code: str, error: str
) -> None:
    with pytest.raises(BlenderError, match=error):
        any_blender.run(code)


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


def test_code_is_sent_once_in_the_format_the_addon_answers(service: Service) -> None:
    received: list[bytes] = []

    def answer_like_the_official_addon(connection: socket.socket) -> None:
        request = b""
        while chunk := connection.recv(65536):
            request += chunk
            if request.endswith(b"\0"):
                connection.sendall(OK)
                break
        received.append(request)

    with service(answer_like_the_official_addon) as port:
        result = LiveBlender(port=port).run("result = {}")

    assert result == {}
    assert sorted(received) == sorted(
        [OFFICIAL.request(""), COMMUNITY.request(""), OFFICIAL.request("result = {}")]
    )


def test_closed_port_is_reported_as_no_blender_listening(unused_port: int) -> None:
    with pytest.raises(BlenderUnreachableError) as raised:
        LiveBlender(port=unused_port).run("result = {}")

    assert f"No Blender is listening on 127.0.0.1:{unused_port}" in str(raised.value)
    assert PORT_VARIABLE in str(raised.value)


def test_addon_that_stays_silent_is_reported_after_the_handshake_timeout() -> None:
    with socket.create_server(("127.0.0.1", 0)) as nobody_accepts:
        port = nobody_accepts.getsockname()[1]
        blender = LiveBlender(port=port, timeout=5, handshake_timeout=0.2)
        started = time.monotonic()
        with pytest.raises(BlenderUnreachableError, match=r"within 0\.2 seconds"):
            blender.run("result = {}")

    assert time.monotonic() - started < blender.timeout


@pytest.mark.parametrize("no_addon", [hang_up, answer_like_a_web_server])
def test_service_that_is_no_addon_is_reported_at_once(
    service: Service, no_addon: Callable[[socket.socket], None]
) -> None:
    with (
        service(no_addon) as port,
        pytest.raises(BlenderUnreachableError, match="did not answer like"),
    ):
        LiveBlender(port=port).run("result = {}")


@pytest.mark.parametrize("no_addon", [greet_like_a_shell_server, keep_talking])
def test_service_that_never_answers_is_reported_after_the_handshake_timeout(
    service: Service, no_addon: Callable[[socket.socket], None]
) -> None:
    with (
        service(no_addon) as port,
        pytest.raises(BlenderUnreachableError, match=r"within 0\.2 seconds"),
    ):
        LiveBlender(port=port, timeout=5, handshake_timeout=0.2).run("result = {}")


def test_peer_that_left_before_the_request_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def connect_to_a_peer_that_left(blender: LiveBlender) -> socket.socket:
        ours, theirs = socket.socketpair()
        theirs.close()
        return ours

    monkeypatch.setattr(LiveBlender, "_connect", connect_to_a_peer_that_left)

    with pytest.raises(BlenderUnreachableError, match="did not answer like"):
        LiveBlender().run("result = {}")


def test_code_may_take_longer_than_the_handshake(live_blender: LiveBlender) -> None:
    blender = LiveBlender(port=live_blender.port, handshake_timeout=0.5)

    assert blender.run(SLOW) == {"slept": True}


def test_second_run_waits_for_the_first_instead_of_timing_out(
    live_blender: LiveBlender,
) -> None:
    blender = LiveBlender(port=live_blender.port, handshake_timeout=0.5)

    with ThreadPoolExecutor() as threads:
        first = threads.submit(blender.run, SLOW)
        time.sleep(0.3)
        second = threads.submit(blender.run, SLOW)

    assert first.result() == second.result() == {"slept": True}


def test_blender_that_does_not_finish_is_reported_after_the_timeout(
    addon_answering: AddonAnswering,
) -> None:
    with (
        addon_answering(None) as (port, _),
        pytest.raises(BlenderUnreachableError, match=r"finish within 0\.2 seconds"),
    ):
        LiveBlender(port=port, timeout=0.2, handshake_timeout=5).run("result = {}")


@pytest.mark.parametrize("answer", [b"", b'{"status": "ok", "resu', b"not JSON\0"])
def test_answer_that_is_cut_short_or_garbled_is_reported(
    addon_answering: AddonAnswering, answer: bytes
) -> None:
    with (
        addon_answering(answer) as (port, _),
        pytest.raises(BlenderUnreachableError, match="without a usable answer"),
    ):
        LiveBlender(port=port).run("result = {}")


def test_answer_that_is_garbled_ends_the_wait_at_once(service: Service) -> None:
    with (
        service(garble_the_answer_and_stay) as port,
        pytest.raises(BlenderUnreachableError, match="without a usable answer"),
    ):
        LiveBlender(port=port, timeout=5).run("result = {}")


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


def test_fake_addon_records_the_requests_that_carry_code(
    addon_answering: AddonAnswering,
) -> None:
    with addon_answering(OK) as (port, requests):
        LiveBlender(port=port).run("result = {}")

    assert requests == [OFFICIAL.request("result = {}")]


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
