import contextlib
import io
import json
import select
import socket
import sys
from pathlib import Path

import bpy


def execute(command: dict[str, object]) -> dict[str, object]:
    if command.get("type") != "execute_code":
        return {
            "status": "error",
            "message": f"Unknown command type: {command.get('type')}",
        }
    printed = io.StringIO()
    try:
        with contextlib.redirect_stdout(printed):
            exec(command["params"]["code"], {"bpy": bpy})
    except Exception as error:
        return {"status": "error", "message": str(error)}
    result = {"executed": True, "result": printed.getvalue()}
    return {"status": "success", "result": result}


def receive(connection: socket.socket) -> bytes:
    with contextlib.suppress(OSError):
        return connection.recv(8192)
    return b""


def main() -> None:
    port_file = Path(sys.argv[-1])
    listener = socket.create_server(("127.0.0.1", 0))
    partial = port_file.with_suffix(".part")
    partial.write_text(str(listener.getsockname()[1]))
    partial.replace(port_file)
    received: dict[socket.socket, bytes] = {}
    while True:
        readable, _, _ = select.select([listener, *received], [], [])
        for ready in readable:
            if ready is listener:
                received[listener.accept()[0]] = b""
                continue
            chunk = receive(ready)
            received[ready] += chunk
            if not chunk:
                ready.close()
                del received[ready]
                continue
            try:
                command = json.loads(received[ready].decode())
            except ValueError:
                continue
            received[ready] = b""
            with contextlib.suppress(OSError):
                ready.sendall(json.dumps(execute(command)).encode())


if __name__ == "__main__":
    main()
