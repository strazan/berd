import json
import os
import socket
from dataclasses import dataclass
from typing import Any, Self

HOST = "127.0.0.1"
DEFAULT_PORT = 9876
PORT_VARIABLE = "BLENDER_MCP_PORT"
CONNECT_TIMEOUT = 5.0
DEFAULT_TIMEOUT = 300.0
END_OF_MESSAGE = b"\0"


class BlenderUnreachableError(ConnectionError):
    pass


class BlenderError(RuntimeError):
    pass


def exception_in(traceback: str) -> str:
    lines = traceback.strip().splitlines()
    frames = [index for index, line in enumerate(lines) if line.startswith(" ")]
    return "\n".join(lines[frames[-1] + 1 :] if frames else lines) or traceback


@dataclass(frozen=True)
class LiveBlender:
    port: int = DEFAULT_PORT
    timeout: float = DEFAULT_TIMEOUT

    @classmethod
    def from_environment(cls) -> Self:
        port = os.environ.get(PORT_VARIABLE, str(DEFAULT_PORT))
        if not port.isdecimal() or not 0 < int(port) < 65536:
            raise ValueError(f"{PORT_VARIABLE} must be a port number, not {port!r}.")
        return cls(port=int(port))

    def run(self, code: str) -> dict[str, Any]:
        reply = self._exchange({"type": "execute", "code": code, "strict_json": True})
        if reply.get("status") == "ok" and isinstance(reply.get("result"), dict):
            return reply["result"]
        if reply.get("status") == "error" and isinstance(reply.get("message"), str):
            error = BlenderError(exception_in(reply["message"]))
            error.add_note(reply["message"])
            raise error
        raise BlenderUnreachableError(
            f"{self._address} did not answer like the MCP add-on of Blender."
        )

    @property
    def _address(self) -> str:
        return f"{HOST}:{self.port}"

    def _exchange(self, request: dict[str, Any]) -> dict[str, Any]:
        try:
            connection = socket.create_connection(
                (HOST, self.port), timeout=CONNECT_TIMEOUT
            )
        except OSError as error:
            raise BlenderUnreachableError(
                f"No Blender is listening on {self._address}. Start Blender with its "
                f"MCP add-on enabled, or set {PORT_VARIABLE} to the port of the add-on."
            ) from error
        received = bytearray()
        try:
            with connection:
                connection.settimeout(self.timeout)
                connection.sendall(json.dumps(request).encode() + END_OF_MESSAGE)
                while END_OF_MESSAGE not in received:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    received += chunk
        except TimeoutError as error:
            raise BlenderUnreachableError(
                f"Blender on {self._address} did not answer within {self.timeout:g} "
                "seconds. It is busy, or the add-on on that port is not the MCP "
                "add-on of Blender."
            ) from error
        except OSError as error:
            raise BlenderUnreachableError(
                f"The connection to Blender on {self._address} failed: {error}"
            ) from error
        message, end, _ = bytes(received).partition(END_OF_MESSAGE)
        try:
            reply = json.loads(message) if end else None
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            raise BlenderUnreachableError(
                f"{self._address} closed the connection without a complete answer."
            )
        return reply
