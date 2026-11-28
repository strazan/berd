import json
import os
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Any

import modal
from modal.exception import AuthError

from blendercloud import blender_scripts, in_workstation, scene_files
from blendercloud.core.live_blender import (
    DEFAULT_TIMEOUT,
    HANDSHAKE_TIMEOUT,
    PORT_VARIABLE,
    BlenderError,
    BlenderUnreachableError,
    LiveBlender,
)
from blendercloud.core.modal_sign_in import no_token, token_found
from blendercloud.core.modal_storage import ModalVolumeStorage
from blendercloud.core.snapshot import (
    MANIFEST_NAME,
    Finding,
    Manifest,
    PreflightError,
    SnapshotError,
    remove_what_is_there,
    snapshot_prefix,
)
from blendercloud.core.storage import Storage
from blendercloud.core.storage_setting import MODAL_VOLUME
from blendercloud.scene_files import (
    Folder,
    Sent,
    no_project_for,
    not_sent,
    path_in,
    to_send,
)
from blendercloud.workstation import (
    ANSWER_SECONDS,
    APP_NAME,
    SANDBOX,
    WORKSTATION_VARIABLE,
    WorkstationError,
    asked,
    kept_name,
    running,
    staging_prefix,
)

PYTHON = "python"
NO_WORKSTATION = "No workstation named"
OPEN_SCENE = files(blender_scripts).joinpath("open_scene.py")
SEQUENCE_FILES = files(blender_scripts).joinpath("sequence_files.py")
PACKAGE_PARENT = str(PurePosixPath(SANDBOX.package).parent)
RUN_SECONDS = DEFAULT_TIMEOUT + HANDSHAKE_TIMEOUT + ANSWER_SECONDS
SNAPSHOT_SECONDS = 1800.0
SCENE_SECONDS = 1800.0
SCENE_FOLDER_HEX_BYTES = 4


@dataclass(frozen=True)
class WorkstationBlender:
    name: str
    app_name: str = APP_NAME

    def script(self, name: str) -> str:
        return f"{SANDBOX.package}/blender_scripts/{name}"

    def read_file(self, path: str) -> bytes:
        return asked(
            ANSWER_SECONDS,
            f"{path} of workstation {self.name} was read",
            "Try again.",
            partial(self._read_file, path),
        )

    def run(self, code: str) -> dict[str, Any]:
        answer = asked(
            RUN_SECONDS,
            f"the Blender of workstation {self.name} was to run Python",
            "The code may have run there, or still run: look at the scene before "
            "you run it again.",
            partial(self._ask, "run", code),
        )
        return self._checked(answer)["result"]

    def open_scene(self, scene: Path, project: Path | None = None) -> dict[str, Any]:
        refusal = None if project is None else no_project_for(scene, project)
        if refusal:
            raise WorkstationError(refusal)
        folder = Folder(
            here=scene.parent if project is None else project,
            there=f"{SANDBOX.scenes}/{secrets.token_hex(SCENE_FOLDER_HEX_BYTES)}",
            of_a_project=project is not None,
        )
        there = f"{folder.there}/{path_in(folder.here, scene)}"
        files = f"beside {scene}" if project is None else f"{scene} uses from {project}"
        asked(
            SCENE_SECONDS,
            f"{scene} was sent to workstation {self.name}",
            "What was open there is still open. Try again.",
            partial(self._copy_into_the_workstation, [(scene, there)]),
        )
        open_it = (
            f"{SEQUENCE_FILES.read_text()}\n\n{OPEN_SCENE.read_text()}\n\n"
            f"result = open_scene({there!r}, files_of_sequences)\n"
        )
        opened = self.run(open_it)
        sent = Sent()
        for _ in range(scene_files.MAX_ROUNDS):
            sending = to_send(folder, opened["missing_files"], sent)
            if not sending:
                break
            asked(
                SCENE_SECONDS,
                f"the files {files} were sent to workstation {self.name}",
                "The scene is open there without them. Try again.",
                partial(self._copy_into_the_workstation, sending),
            )
            opened = self.run(open_it)
        opened |= {
            "files_sent": sent.files,
            "not_sent": not_sent(folder, opened["missing_files"], sent),
        }
        return opened if project is None else opened | {"project": folder.there}

    def save_snapshot(
        self, storage: Storage, *, project: Path | None = None, force: bool = False
    ) -> Manifest:
        if not isinstance(storage, ModalVolumeStorage):
            if not token_found():
                raise SnapshotError(no_token())
            raise SnapshotError(
                f"A snapshot of workstation {self.name} is saved in a Modal Volume, "
                "which the workstation mounts. Set BLENDERCLOUD_STORAGE to "
                f"{MODAL_VOLUME}<volume> for `bcloud up` and for this command."
            )
        wanted = {
            "volume": storage.volume,
            "session_file": SANDBOX.session_file,
            "folder": SANDBOX.storage,
            "project": project and project.as_posix(),
            "force": force,
        }
        answer = asked(
            SNAPSHOT_SECONDS,
            f"workstation {self.name} was to save a snapshot",
            f"No snapshot was saved. What the workstation wrote for it stays under "
            f"{staging_prefix(self.name)} of the Volume. Saving again is safe: it "
            "makes a new snapshot.",
            partial(self._ask, "snapshot", json.dumps(wanted)),
        )
        answer = self._checked(answer)
        if answer["status"] == in_workstation.OTHER_VOLUME:
            raise SnapshotError(self._saves_elsewhere(answer["volume"], storage.volume))
        if answer["status"] == in_workstation.NOT_READY:
            raise PreflightError([Finding(**found) for found in answer["findings"]])
        if answer["status"] == in_workstation.SNAPSHOT_FAILED:
            raise SnapshotError(f"In workstation {self.name}: {answer['message']}")
        manifest = Manifest.from_json(answer["manifest"])
        staged = staging_prefix(self.name)
        saved = snapshot_prefix(manifest.snapshot_id)
        keys = [
            found.key.removeprefix(staged) for found in storage.list(staged + saved)
        ]
        try:
            for key in sorted(keys, key=lambda key: key.endswith("/" + MANIFEST_NAME)):
                storage.rename(staged + key, key)
        except Exception:
            remove_what_is_there(storage, [*(staged + key for key in keys), *keys])
            raise
        return manifest

    def _saves_elsewhere(self, mounted: str | None, asked: str) -> str:
        if mounted is None:
            return (
                f"Workstation {self.name} was started without a storage in a Modal "
                "Volume, so it has nowhere to save a snapshot. Stop it with "
                f"`bcloud down --name {self.name}` and start it again with "
                f"BLENDERCLOUD_STORAGE={MODAL_VOLUME}{asked}. What is open in it is "
                "lost by that."
            )
        return (
            f"Workstation {self.name} saves its snapshots in {MODAL_VOLUME}{mounted}, "
            f"and this command stores in {MODAL_VOLUME}{asked}. Set "
            f"BLENDERCLOUD_STORAGE to {MODAL_VOLUME}{mounted}."
        )

    def _checked(self, answer: dict[str, Any]) -> dict[str, Any]:
        if answer["status"] == in_workstation.BLENDER_FAILED:
            error = BlenderError(answer["message"])
            for note in answer["notes"]:
                error.add_note(note)
            raise error
        if answer["status"] == in_workstation.BLENDER_UNREACHABLE:
            raise BlenderUnreachableError(
                f"In workstation {self.name}: {answer['message']}"
            )
        return answer

    def _copy_into_the_workstation(self, files: Sequence[tuple[Path, str]]) -> None:
        sandbox = self._sandbox()
        for here, there in files:
            sandbox.filesystem.copy_from_local(here, there)

    def _read_file(self, path: str) -> bytes:
        process = self._sandbox().exec("cat", path, text=False)
        data = process.stdout.read()
        if process.wait() != 0:
            raise WorkstationError(
                f"Workstation {self.name} could not read {path}: "
                f"{process.stderr.read().decode(errors='replace').strip()}"
            )
        return data

    def _sandbox(self) -> modal.Sandbox:
        sandbox = running(self.app_name, self.name)
        if sandbox is None:
            raise BlenderUnreachableError(
                f"{NO_WORKSTATION} {self.name} is running. "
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
            env={
                PORT_VARIABLE: str(SANDBOX.blender_port),
                in_workstation.USED_VARIABLE: SANDBOX.used_marker,
            },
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


@dataclass
class Choice:
    workstation: str | None = None
    for_good: bool = False


OF_THIS_PROCESS = Choice()


def use_workstation(name: str | None, for_good: bool = False) -> None:
    OF_THIS_PROCESS.workstation = name
    OF_THIS_PROCESS.for_good = for_good and name is not None


def let_go_of_the_workstation() -> None:
    if not OF_THIS_PROCESS.for_good:
        OF_THIS_PROCESS.workstation = None


def workstation_of_this_process() -> str | None:
    return OF_THIS_PROCESS.workstation


def open_scene(name: str, scene: Path, project: Path | None = None) -> dict[str, Any]:
    return WorkstationBlender(name).open_scene(scene, project)


def workstation_of_this_machine() -> WorkstationBlender | None:
    name = kept_name()
    if name is None or not token_found():
        return None
    try:
        found = asked(
            ANSWER_SECONDS,
            f"workstation {name} of this machine was looked for",
            "Try again.",
            partial(running, APP_NAME, name),
        )
    except AuthError:
        return None
    return WorkstationBlender(name) if found is not None else None


def chosen_blender(workstation: str | None = None) -> LiveBlender | WorkstationBlender:
    name = (
        workstation
        or OF_THIS_PROCESS.workstation
        or os.environ.get(WORKSTATION_VARIABLE)
    )
    if name:
        return WorkstationBlender(name)
    on_this_machine = LiveBlender.from_environment()
    if on_this_machine.listens():
        return on_this_machine
    return workstation_of_this_machine() or on_this_machine
