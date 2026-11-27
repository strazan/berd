import json
import os
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import modal

from blendercloud import in_workstation
from blendercloud.core.live_blender import (
    PORT_VARIABLE,
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)
from blendercloud.workstation import (
    APP_NAME,
    SANDBOX,
    WORKSTATION_VARIABLE,
    WorkstationError,
    running,
)

PYTHON = "python"
PACKAGE_PARENT = str(PurePosixPath(SANDBOX.package).parent)


@dataclass(frozen=True)
class WorkstationBlender:
    name: str
    app_name: str = APP_NAME

    def script(self, name: str) -> str:
        return f"{SANDBOX.package}/blender_scripts/{name}"

    def read_file(self, path: str) -> bytes:
        process = self._sandbox().exec("cat", path, text=False)
        data = process.stdout.read()
        if process.wait() != 0:
            raise WorkstationError(
                f"Workstation {self.name} could not read {path}: "
                f"{process.stderr.read().decode(errors='replace').strip()}"
            )
        return data

    def run(self, code: str) -> dict[str, Any]:
        answer = self._ask("run", code)
        if answer["status"] == in_workstation.BLENDER_FAILED:
            error = BlenderError(answer["message"])
            for note in answer["notes"]:
                error.add_note(note)
            raise error
        if answer["status"] == in_workstation.BLENDER_UNREACHABLE:
            raise BlenderUnreachableError(
                f"In workstation {self.name}: {answer['message']}"
            )
        return answer["result"]

    def _sandbox(self) -> modal.Sandbox:
        sandbox = running(self.app_name, self.name)
        if sandbox is None:
            raise BlenderUnreachableError(
                f"No workstation named {self.name} is running. "
                f"Start it with `bcloud up --name {self.name}`."
            )
        return sandbox

    def _ask(self, command: str, request: str) -> dict[str, Any]:
        process = self._sandbox().exec(
            PYTHON,
            "-m",
            in_workstation.__name__,
            command,
            workdir=PACKAGE_PARENT,
            env={PORT_VARIABLE: str(SANDBOX.blender_port)},
        )
        process.stdin.write(request)
        process.stdin.write_eof()
        process.stdin.drain()
        output = process.stdout.read()
        if process.wait() != 0:
            raise WorkstationError(
                f"Workstation {self.name} could not {command}: "
                f"{process.stderr.read().strip()}"
            )
        return json.loads(output)


def chosen_blender(workstation: str | None = None) -> LiveBlender | WorkstationBlender:
    name = workstation or os.environ.get(WORKSTATION_VARIABLE)
    if name:
        return WorkstationBlender(name)
    return LiveBlender.from_environment()
