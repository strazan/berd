import json
import os
import select
import socket
import traceback

import bpy

HOST = "127.0.0.1"
PORT_VARIABLE = "BLENDER_MCP_PORT"
DEFAULT_PORT = 9876
END_OF_MESSAGE = b"\0"
REQUEST_SECONDS = 10
POLL_SECONDS = 0.05
FOLLOW_UP_SECONDS = 0.05
REQUESTS_PER_POLL = 2


def failed(message: str) -> dict[str, object]:
    return {"status": "error", "message": message}


def execute(request: bytes) -> dict[str, object]:
    try:
        message = json.loads(request)
    except ValueError as error:
        return failed(f"The request is not JSON: {error}")
    if not isinstance(message, dict) or message.get("type") != "execute":
        return failed(f"Unknown request: {message!r}")
    namespace: dict[str, object] = {"result": {}}
    try:
        exec(message.get("code", ""), namespace)
    except Exception:
        return failed(traceback.format_exc())
    result = namespace["result"]
    if not isinstance(result, dict):
        return failed(f"`result` must be a dict, not {type(result).__name__}.")
    try:
        json.dumps(result)
    except (TypeError, ValueError) as error:
        return failed(f"`result` cannot be written as JSON: {error}")
    return {"status": "ok", "result": result}


def answer(listener: socket.socket) -> bool:
    connection, _ = listener.accept()
    with connection:
        connection.settimeout(REQUEST_SECONDS)
        request = bytearray()
        try:
            while END_OF_MESSAGE not in request:
                chunk = connection.recv(65536)
                if not chunk:
                    return False
                request += chunk
            reply = execute(bytes(request).partition(END_OF_MESSAGE)[0])
            connection.sendall(json.dumps(reply).encode() + END_OF_MESSAGE)
        except OSError:
            return False
    return True


def listen() -> socket.socket:
    port = int(os.environ.get(PORT_VARIABLE, DEFAULT_PORT))
    return socket.create_server((HOST, port))


def main() -> None:
    if bpy.app.background:
        listener = listen()
        while True:
            answer(listener)

    listeners: list[socket.socket] = []

    def poll() -> float:
        if not listeners:
            listeners.append(listen())
        answered, wait = 0, 0.0
        while (
            answered < REQUESTS_PER_POLL and select.select(listeners, [], [], wait)[0]
        ):
            if answer(listeners[0]):
                answered += 1
                wait = FOLLOW_UP_SECONDS
        return POLL_SECONDS

    bpy.app.timers.register(poll, persistent=True)


if __name__ == "__main__":
    main()
