import contextlib
import os
import selectors
import socket
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from blendercloud import blender_scripts
from blendercloud.core.wire_formats import WIRE_FORMATS, WireFormat

SCRIPTS = Path(blender_scripts.__file__).parent
HOST = "127.0.0.1"
DEFAULT_PORT = 9876
PORT_VARIABLE = "BLENDER_MCP_PORT"
CONNECT_TIMEOUT = 5.0
HANDSHAKE_TIMEOUT = 10.0
DEFAULT_TIMEOUT = 300.0
HELLO = ""
NOTHING_LISTENS = "No Blender is listening on"
ONE_RUN_AT_A_TIME = threading.Lock()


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
    handshake_timeout: float = HANDSHAKE_TIMEOUT

    @classmethod
    def from_environment(cls) -> Self:
        port = os.environ.get(PORT_VARIABLE, str(DEFAULT_PORT))
        if not port.isdecimal() or not 0 < int(port) < 65536:
            raise ValueError(f"{PORT_VARIABLE} must be a port number, not {port!r}.")
        return cls(port=int(port))

    def script(self, name: str) -> str:
        return str(SCRIPTS / name)

    def read_file(self, path: str) -> bytes:
        return Path(path).read_bytes()

    def listens(self) -> bool:
        try:
            self._connect().close()
        except BlenderUnreachableError:
            return False
        return True

    def run(self, code: str) -> dict[str, Any]:
        with ONE_RUN_AT_A_TIME:
            answer = self._answer(self._wire_format(), code)
        if isinstance(answer, dict):
            status, message = answer.get("status"), answer.get("message")
            if status == "ok" and isinstance(answer.get("result"), dict):
                return answer["result"]
            if status == "error" and isinstance(message, str):
                error = BlenderError(exception_in(message))
                error.add_note(message)
                raise error
        raise BlenderUnreachableError(self._unlike_an_addon)

    @property
    def _address(self) -> str:
        return f"{HOST}:{self.port}"

    @property
    def _unlike_an_addon(self) -> str:
        return (
            f"What listens on {self._address} did not answer like a Blender MCP "
            "add-on. The add-ons of Blender Lab and of mcp-for-blender are supported."
        )

    def _wire_format(self) -> WireFormat:
        try:
            answered = self._first_answer(WIRE_FORMATS, HELLO, self.handshake_timeout)
        except TimeoutError as error:
            raise BlenderUnreachableError(
                f"Blender on {self._address} did not answer within "
                f"{self.handshake_timeout:g} seconds. It is busy, or what listens on "
                "that port is not a Blender MCP add-on."
            ) from error
        if answered is None:
            raise BlenderUnreachableError(self._unlike_an_addon)
        return answered[0]

    def _answer(self, wire_format: WireFormat, code: str) -> Any:
        try:
            answered = self._first_answer([wire_format], code, self.timeout)
        except TimeoutError as error:
            raise BlenderUnreachableError(
                f"Blender on {self._address} did not finish within {self.timeout:g} "
                "seconds."
            ) from error
        if answered is None:
            raise BlenderUnreachableError(
                f"Blender on {self._address} ended the connection without a usable "
                "answer. It may have quit."
            )
        return answered[1]

    def _first_answer(
        self, wire_formats: Sequence[WireFormat], code: str, timeout: float
    ) -> tuple[WireFormat, Any] | None:
        deadline = time.monotonic() + timeout
        with contextlib.ExitStack() as stack:
            selector = stack.enter_context(selectors.DefaultSelector())
            for wire_format in wire_formats:
                connection = stack.enter_context(self._connect())
                with contextlib.suppress(OSError):
                    connection.sendall(wire_format.request(code))
                    waiting = (wire_format, bytearray())
                    selector.register(connection, selectors.EVENT_READ, waiting)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not (ready := selector.select(remaining)):
                    raise TimeoutError
                for key, _ in ready:
                    wire_format, received = key.data
                    try:
                        chunk = key.fileobj.recv(65536)
                        received += chunk
                        answer = wire_format.answer(bytes(received))
                    except (OSError, ValueError):
                        chunk, answer = b"", None
                    if answer is not None:
                        return wire_format, answer
                    if not chunk:
                        selector.unregister(key.fileobj)
        return None

    def _connect(self) -> socket.socket:
        try:
            return socket.create_connection((HOST, self.port), timeout=CONNECT_TIMEOUT)
        except OSError as error:
            raise BlenderUnreachableError(
                f"{NOTHING_LISTENS} {self._address}. Start Blender with an "
                "MCP add-on enabled; `bcloud blender addon` puts the one of bcloud "
                f"into it. Or set {PORT_VARIABLE} to the port of the add-on."
            ) from error
