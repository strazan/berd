import errno
import json
import socket
import uuid
from pathlib import Path
from typing import Any

import pytest

from blendercloud import blender_scripts
from blendercloud.core.live_blender import (
    BlenderError,
    LiveBlender,
)
from blendercloud.core.look import look
from blendercloud.core.wire_formats import OFFICIAL

SCRIPT = Path(blender_scripts.__file__).with_name("python_socket.py")
START_SECONDS = 120
SCREEN = "-screen 0 1280x800x24"
JPEG_MAGIC = b"\xff\xd8\xff"
END_OF_MESSAGE = b"\0"
ANSWER_SECONDS = 3
MARKED = {"status": "ok", "result": {"marked": True}}
ADD_A_SPHERE = """
import bpy

bpy.ops.mesh.primitive_uv_sphere_add()
kept_between_runs = True
result = {"objects": len(bpy.data.objects)}
"""
WHERE_BLENDER_LISTENS = """
import gc
import socket


def waits_for_connections(found):
    if not isinstance(found, socket.socket) or found.fileno() < 0:
        return False
    if found.type != socket.SOCK_STREAM:
        return False
    if found.family not in (socket.AF_INET, socket.AF_INET6):
        return False
    try:
        found.getpeername()
    except OSError:
        return found.getsockname()[1] != 0
    return False


result = {
    "listening_on": sorted(
        list(found.getsockname()[:2])
        for found in gc.get_objects()
        if waits_for_connections(found)
    )
}
"""
COUNT_OBJECTS = """
import bpy

result = {
    "objects": len(bpy.data.objects),
    "names_of_the_run_before": "kept_between_runs" in globals(),
}
"""


def exchange(blender: LiveBlender, sent: bytes) -> bytes:
    with socket.create_connection(
        ("127.0.0.1", blender.port), timeout=30
    ) as connection:
        connection.sendall(sent)
        connection.shutdown(socket.SHUT_WR)
        received = bytearray()
        while chunk := connection.recv(65536):
            received += chunk
    return bytes(received)


def test_python_sent_to_the_port_runs_in_blender_and_its_result_comes_back(
    blender_on_its_port: LiveBlender,
) -> None:
    answer = blender_on_its_port.run(
        "import bpy\nresult = {'blender': bpy.app.version_string, 'sum': 1 + 1}"
    )

    assert answer["sum"] == 2
    assert answer["blender"].startswith("5.")


def test_code_that_sets_no_result_answers_with_an_empty_one(
    blender_on_its_port: LiveBlender,
) -> None:
    assert blender_on_its_port.run("import bpy\nbpy.context.scene.frame_set(3)") == {}


def test_what_code_does_to_the_scene_stays_and_its_names_do_not(
    blender_on_its_port: LiveBlender,
) -> None:
    before = blender_on_its_port.run(COUNT_OBJECTS)["objects"]

    added = blender_on_its_port.run(ADD_A_SPHERE)
    after = blender_on_its_port.run(COUNT_OBJECTS)

    assert added == {"objects": before + 1}
    assert after == {"objects": before + 1, "names_of_the_run_before": False}


def test_code_that_raises_comes_back_as_the_error_with_its_traceback(
    blender_on_its_port: LiveBlender,
) -> None:
    with pytest.raises(BlenderError) as failure:
        blender_on_its_port.run("def halve(number):\n    return number / 0\n\nhalve(4)")

    assert str(failure.value) == "ZeroDivisionError: division by zero"
    assert "in halve" in "".join(failure.value.__notes__)


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("result = [1, 2]", "`result` must be a dict, not list."),
        (
            "import bpy\nresult = {'scene': bpy.context.scene}",
            "`result` cannot be written as JSON: "
            "Object of type Scene is not JSON serializable",
        ),
    ],
)
def test_result_that_cannot_be_sent_back_is_an_error_that_says_why(
    blender_on_its_port: LiveBlender, code: str, reason: str
) -> None:
    with pytest.raises(BlenderError) as failure:
        blender_on_its_port.run(code)

    assert str(failure.value) == reason


@pytest.mark.parametrize(
    ("request_", "reason"),
    [
        (b'{"type": "render"}', "Unknown request: {'type': 'render'}"),
        (b"[1]", "Unknown request: [1]"),
        (b"not json", "The request is not JSON: Expecting value"),
    ],
)
def test_request_that_is_no_code_to_run_is_answered_with_an_error(
    blender_on_its_port: LiveBlender, request_: bytes, reason: str
) -> None:
    received = exchange(blender_on_its_port, request_ + END_OF_MESSAGE)

    answer = json.loads(received.rstrip(END_OF_MESSAGE))
    assert received.endswith(END_OF_MESSAGE)
    assert answer["status"] == "error"
    assert answer["message"].startswith(reason)


def test_request_a_web_page_can_send_runs_nothing(
    blender_on_its_port: LiveBlender,
) -> None:
    before = blender_on_its_port.run(COUNT_OBJECTS)["objects"]
    code = json.dumps({"type": "execute", "code": ADD_A_SPHERE}).encode()
    posted = (
        b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: text/plain\r\n"
        b"Content-Length: %d\r\n\r\n%b" % (len(code) + 1, code + END_OF_MESSAGE)
    )

    received = exchange(blender_on_its_port, posted)

    answer = json.loads(received.rstrip(END_OF_MESSAGE))
    assert answer["status"] == "error"
    assert answer["message"].startswith("The request is not JSON")
    assert blender_on_its_port.run(COUNT_OBJECTS)["objects"] == before


@pytest.mark.parametrize("sent", [b"", b"\n", b'{"type": "execute", "code": ""}'])
def test_connection_that_ends_before_a_whole_request_gets_no_answer_and_stops_nothing(
    blender_on_its_port: LiveBlender, sent: bytes
) -> None:
    assert exchange(blender_on_its_port, sent) == b""

    assert blender_on_its_port.run("result = {'still': 'there'}") == {"still": "there"}


def address_other_machines_reach() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as outward:
        try:
            outward.connect(("192.0.2.1", 9))
        except OSError:
            pytest.skip("This machine has no address but its own loopback.")
        return outward.getsockname()[0]


def answer_of_the_addon(received: bytes) -> Any:
    try:
        return OFFICIAL.answer(received)
    except ValueError:
        return None


def asked_at(address: str, port: int, code: str) -> Any:
    received = bytearray()
    try:
        with socket.create_connection(
            (address, port), timeout=ANSWER_SECONDS
        ) as connection:
            connection.sendall(OFFICIAL.request(code))
            while answer_of_the_addon(bytes(received)) is None:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                received += chunk
    except OSError:
        return None
    return answer_of_the_addon(bytes(received))


def new_mark() -> str:
    return f"asked_{uuid.uuid4().hex}"


def marking(mark: str) -> str:
    return (
        "import bpy\n"
        f"bpy.app.driver_namespace[{mark!r}] = True\n"
        "result = {'marked': True}"
    )


def marked(blender: LiveBlender, mark: str) -> bool:
    return blender.run(
        f"import bpy\nresult = {{'marked': {mark!r} in bpy.app.driver_namespace}}"
    )["marked"]


def test_port_is_open_to_this_machine_only(blender_on_its_port: LiveBlender) -> None:
    address = address_other_machines_reach()
    port = blender_on_its_port.port
    here, from_outside = new_mark(), new_mark()

    answer_here = asked_at("127.0.0.1", port, marking(here))
    answer_from_outside = asked_at(address, port, marking(from_outside))

    assert not address.startswith("127.")
    assert answer_here == MARKED
    assert marked(blender_on_its_port, here)
    assert answer_from_outside is None
    assert not marked(blender_on_its_port, from_outside)


def test_port_is_open_to_this_machine_only_where_a_connection_from_outside_opens_anyway(
    blender_on_its_port: LiveBlender,
) -> None:
    address = address_other_machines_reach()
    port = blender_on_its_port.port
    from_outside = new_mark()
    try:
        takes_what_comes_from_outside = socket.create_server((address, port))
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            pytest.fail(f"Something listens on {address}:{port}: the add-on itself?")
        pytest.skip(f"Nothing can listen on the outward address here: {error}")

    with takes_what_comes_from_outside:
        socket.create_connection((address, port), timeout=ANSWER_SECONDS).close()
        answer_from_outside = asked_at(address, port, marking(from_outside))

    assert answer_from_outside is None
    assert not marked(blender_on_its_port, from_outside)


@pytest.mark.parametrize(
    "fixture", ["blender_on_its_port", "windowed_blender_on_its_port"]
)
def test_blender_listens_on_the_address_of_this_machine_itself_and_no_other(
    request: pytest.FixtureRequest, fixture: str
) -> None:
    blender: LiveBlender = request.getfixturevalue(fixture)

    listening = blender.run(WHERE_BLENDER_LISTENS)["listening_on"]

    assert listening == [["127.0.0.1", blender.port]]


def test_blender_with_a_window_answers_between_its_redraws(
    windowed_blender_on_its_port: LiveBlender,
) -> None:
    answer = windowed_blender_on_its_port.run(
        "import bpy\n"
        "result = {'windows': len(bpy.context.window_manager.windows), "
        "'background': bpy.app.background}"
    )

    assert answer == {"windows": 1, "background": False}


def test_look_at_the_viewport_works_through_the_port(
    windowed_blender_on_its_port: LiveBlender,
) -> None:
    found = look("viewport", windowed_blender_on_its_port)

    assert found.image.startswith(JPEG_MAGIC)
