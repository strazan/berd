import json
import select
import socket
import sys
import traceback
from pathlib import Path

import bpy

END_OF_MESSAGE = b"\0"
POLL_SECONDS = 0.05
FOLLOW_UP_SECONDS = 0.05
REQUESTS_PER_POLL = 2


def execute(request: bytes) -> dict[str, object]:
    message = json.loads(request)
    if message.get("type") != "execute":
        return {"status": "error", "message": f"Unknown request: {message!r}"}
    if not isinstance(message.get("strict_json"), bool):
        return {"status": "error", "message": "The request has no strict_json."}
    namespace: dict[str, object] = {"result": {}}
    try:
        exec(message["code"], namespace)
    except Exception:
        return {"status": "error", "message": traceback.format_exc()}
    result = namespace["result"]
    if not isinstance(result, dict):
        return {"status": "error", "message": "The result must be a dict."}
    try:
        json.dumps(result)
    except (TypeError, ValueError) as error:
        return {"status": "error", "message": f"The result is not JSON: {error}"}
    return {"status": "ok", "result": result}


def answer(listener: socket.socket) -> bool:
    connection, _ = listener.accept()
    with connection:
        connection.settimeout(10)
        request = bytearray()
        while END_OF_MESSAGE not in request:
            chunk = connection.recv(65536)
            if not chunk:
                return False
            request += chunk
        reply = execute(bytes(request).partition(END_OF_MESSAGE)[0])
        connection.sendall(json.dumps(reply).encode() + END_OF_MESSAGE)
    return True


def viewport_is_laid_out() -> bool:
    return any(
        region.type == "WINDOW" and region.width > 1
        for window in bpy.context.window_manager.windows
        for area in window.screen.areas
        if area.type == "VIEW_3D"
        for region in area.regions
    )


def main() -> None:
    port_file = Path(sys.argv[-1])
    listener = socket.create_server(("127.0.0.1", 0))

    def announce() -> None:
        partial = port_file.with_suffix(".part")
        partial.write_text(str(listener.getsockname()[1]))
        partial.replace(port_file)

    if bpy.app.background:
        announce()
        while True:
            answer(listener)

    def poll() -> float:
        if not port_file.exists() and viewport_is_laid_out():
            announce()
        answered, wait = 0, 0.0
        while (
            answered < REQUESTS_PER_POLL and select.select([listener], [], [], wait)[0]
        ):
            if answer(listener):
                answered += 1
                wait = FOLLOW_UP_SECONDS
        return POLL_SECONDS

    bpy.app.timers.register(poll, persistent=True)


if __name__ == "__main__":
    main()
