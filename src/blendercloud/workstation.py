import argparse
import contextlib
import json
import os
import re
import secrets
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import modal
from modal.exception import AlreadyExistsError, AuthError, ConflictError, NotFoundError

from blendercloud.backends.modal_app import (
    BLENDER,
    WORKER_PLATFORM,
    blender_image,
    with_the_package,
)
from blendercloud.backends.modal_prices import sandbox_hour
from blendercloud.backends.modal_rate_limit import trying_again_when_made_too_fast
from blendercloud.blender_executable import DATA_HOME_VARIABLE, data_folder
from blendercloud.core.blender_lock import PinnedBlender, pinned_blenders
from blendercloud.core.live_blender import PORT_VARIABLE
from blendercloud.core.modal_sign_in import no_token, not_signed_in, token_found
from blendercloud.core.modal_storage import ModalVolumeStorage, volume_named
from blendercloud.core.storage import SEGMENT
from blendercloud.core.storage_setting import MODAL_VOLUME, chosen_storage
from blendercloud.core.time_limit import TookTooLongError, within
from blendercloud.scene_files import no_project_for

APP_NAME = "blendercloud-workstations"
DEFAULT_NAME = "workstation"
WORKSTATION_VARIABLE = "BLENDERCLOUD_WORKSTATION"
NAME_FILE = "workstation-name"
NAME_OF_A_MACHINE = "ws-{digits}"
NAME_HEX_BYTES = 4
MAX_NAME_LENGTH = 63
NAME = re.compile(rf"(?=.{{1,{MAX_NAME_LENGTH}}}\Z){SEGMENT}")
SNAPSHOT_TOOLS = ("blender-asset-tracer",)
VIEWER_PACKAGES = ("novnc", "websockify", "x11vnc", "xvfb")
VIEWER_FILES = "/usr/share/novnc"
VIEWER_PAGE = "vnc.html"
VNC_PORT = 5900
SCREEN = "1920x1080x24"
PASSWORD_LENGTH = 8
CPU_CORES = 2.0
MEMORY_MIB = 4096
LIFETIME = timedelta(hours=8)
IDLE = timedelta(minutes=10)
READY_SECONDS = 120
ANSWER_SECONDS = 60.0
START_SECONDS = 900.0
TOKEN_QUERY = "_modal_connect_token"


class WorkstationError(Exception):
    pass


OpenScene = Callable[[str, Path, Path | None], dict[str, Any]]


def workstation_image(blender: PinnedBlender) -> modal.Image:
    pinned = [f"{name}=={version(name)}" for name in SNAPSHOT_TOOLS]
    return with_the_package(
        blender_image(blender).apt_install(*VIEWER_PACKAGES).pip_install(*pinned)
    )


def staging_prefix(name: str) -> str:
    return f"workstations/{name}/"


@dataclass(frozen=True)
class Machine:
    blender: str = BLENDER
    package: str = "/root/blendercloud"
    session: str = "/run/blendercloud"
    display: int = 1
    viewer_port: int = 6080
    blender_port: int = 9876
    storage: str = "/mnt/blendercloud"
    scenes: str = "/root/scenes"

    @property
    def passwords_file(self) -> str:
        return f"{self.session}/vnc_passwords"

    @property
    def session_file(self) -> str:
        return f"{self.session}/session.json"

    @property
    def window_marker(self) -> str:
        return f"{self.session}/window"


SANDBOX = Machine()


def session_lines(
    lifetime: timedelta,
    idle: timedelta,
    machine: Machine,
    volume: str | None,
    cpu: float,
    memory: int,
) -> list[str]:
    passwords = shlex.quote(machine.passwords_file)
    ends_at = f"$(( $(date +%s) + {int(lifetime.total_seconds())} ))"
    session = (
        '{"control": "%s", "watch": "%s", "ends_at": %d, "idle_seconds": %d, '
        f'"volume": {json.dumps(volume)}, "cpu": {json.dumps(float(cpu))}, '
        f'"memory_mib": {int(memory)}}}\\n'
    )
    return [
        "set -eu",
        "umask 077",
        f"mkdir -p {shlex.quote(machine.session)}",
        "password() { tr -dc A-Za-z0-9 < /dev/urandom "
        f"| head -c {PASSWORD_LENGTH}; }}",
        "control=$(password)",
        "watch=$(password)",
        f'printf \'%s\\n__BEGIN_VIEWONLY__\\n%s\\n\' "$control" "$watch" > {passwords}',
        f'printf \'{session}\' "$control" "$watch" "{ends_at}" '
        f"{int(idle.total_seconds())} > {shlex.quote(machine.session_file)}",
    ]


def screen_lines(machine: Machine) -> list[str]:
    display = f":{machine.display}"
    passwords = shlex.quote(machine.passwords_file)
    return [
        f"Xvfb {display} -screen 0 {SCREEN} -nolisten tcp &",
        f"until [ -e /tmp/.X11-unix/X{machine.display} ]; do sleep 0.1; done",
        f"x11vnc -display {display} -rfbport {VNC_PORT} -localhost -forever "
        f"-shared -passwdfile {passwords} -quiet -bg",
        f"websockify --web {VIEWER_FILES} {machine.viewer_port} "
        f"localhost:{VNC_PORT} > /dev/null 2>&1 &",
        f"export DISPLAY={display} {PORT_VARIABLE}={machine.blender_port}",
    ]


def blender_command(machine: Machine) -> str:
    scripts = f"{machine.package}/blender_scripts"
    return shlex.join(
        [
            machine.blender,
            "--python",
            f"{scripts}/announce_window.py",
            "--python",
            f"{scripts}/python_socket.py",
            "--",
            machine.window_marker,
        ]
    )


def start_command(
    lifetime: timedelta,
    idle: timedelta,
    machine: Machine = SANDBOX,
    *,
    volume: str | None = None,
    cpu: float = CPU_CORES,
    memory: int = MEMORY_MIB,
) -> str:
    return "\n".join(
        [
            *session_lines(lifetime, idle, machine, volume, cpu, memory),
            *screen_lines(machine),
            f"exec {blender_command(machine)}",
        ]
    )


def ready_check(machine: Machine = SANDBOX) -> str:
    return (
        f"test -e {shlex.quote(machine.window_marker)} "
        f"&& echo > /dev/tcp/localhost/{machine.viewer_port} "
        f"&& echo > /dev/tcp/localhost/{machine.blender_port}"
    )


def viewer_link(url: str, token: str, password: str, watch_only: bool = False) -> str:
    settings = {"autoconnect": "1", "resize": "scale"}
    if watch_only:
        settings["view_only"] = "1"
    settings[TOKEN_QUERY] = token
    return f"{url}/{VIEWER_PAGE}?{urlencode(settings)}#password={password}"


def running(app_name: str, name: str) -> modal.Sandbox | None:
    try:
        return modal.Sandbox.from_name(app_name, name)
    except NotFoundError:
        return None


def start(
    app_name: str,
    name: str,
    cpu: float,
    memory: int,
    lifetime: timedelta,
    idle: timedelta,
    volume: str | None = None,
) -> modal.Sandbox:
    blender = pinned_blenders(WORKER_PLATFORM)[0]
    volumes = {}
    if volume:
        staging = "/" + staging_prefix(name).rstrip("/")
        volumes[SANDBOX.storage] = volume_named(volume, create=True).with_mount_options(
            sub_path=staging
        )
    app = trying_again_when_made_too_fast(
        partial(modal.App.lookup, app_name, create_if_missing=True)
    )
    try:
        return modal.Sandbox.create(
            "bash",
            "-c",
            start_command(lifetime, idle, volume=volume, cpu=cpu, memory=memory),
            app=app,
            name=name,
            image=workstation_image(blender),
            cpu=cpu,
            memory=memory,
            timeout=int(lifetime.total_seconds()),
            idle_timeout=int(idle.total_seconds()),
            readiness_probe=modal.Probe.with_exec("bash", "-c", ready_check()),
            volumes=volumes,
        )
    except AlreadyExistsError:
        return modal.Sandbox.from_name(app_name, name)


def asked[Answer](
    seconds: float, what: str, then: str, work: Callable[[], Answer]
) -> Answer:
    try:
        return within(seconds, work)
    except TookTooLongError as error:
        raise WorkstationError(
            f"Modal did not answer within {seconds:g} seconds when {what}. {then}"
        ) from error


def output_of(sandbox: modal.Sandbox, *command: str) -> str:
    process = sandbox.exec(*command)
    output = process.stdout.read()
    if process.wait() != 0:
        raise WorkstationError(
            f"{shlex.join(command)} failed in the workstation: "
            f"{process.stderr.read().strip()}"
        )
    return output


def up(
    name: str = DEFAULT_NAME,
    app_name: str = APP_NAME,
    *,
    cpu: float = CPU_CORES,
    memory: int = MEMORY_MIB,
    lifetime: timedelta = LIFETIME,
    idle: timedelta = IDLE,
    ready_seconds: int = READY_SECONDS,
    volume: str | None = None,
) -> dict[str, Any]:
    commands = (
        f"run `bcloud up --name {name}` again for its links, or "
        f"`bcloud down --name {name}` to stop it."
    )
    runs = f"Workstation {name} runs and costs until it ends: {commands}"
    sandbox = asked(
        ANSWER_SECONDS,
        f"workstation {name} was looked for",
        "Nothing was started. Try again.",
        partial(running, app_name, name),
    ) or asked(
        START_SECONDS,
        f"workstation {name} was to be started",
        f"A workstation that started all the same runs and costs: {commands}",
        partial(start, app_name, name, cpu, memory, lifetime, idle, volume),
    )
    try:
        asked(
            ready_seconds + ANSWER_SECONDS,
            "the window of Blender was waited for",
            runs,
            partial(sandbox.wait_until_ready, timeout=ready_seconds),
        )
    except (modal.exception.TimeoutError, ConflictError) as error:
        output, status = asked(
            ANSWER_SECONDS,
            "the workstation was asked whether it has ended",
            runs,
            lambda: (
                f"Its output is at {sandbox.get_dashboard_url()}.",
                sandbox.poll(),
            ),
        )
        if status is not None:
            raise WorkstationError(
                f"Workstation {name} ended before its viewer was ready. {output}"
            ) from error
        asked(
            ANSWER_SECONDS,
            "the workstation was to be stopped, because Blender did not open its "
            "window",
            runs,
            partial(sandbox.terminate, wait=True),
        )
        raise WorkstationError(
            f"Blender did not open its window in workstation {name} within "
            f"{ready_seconds} seconds, so the workstation was stopped. {output}"
        ) from error
    written = asked(
        ANSWER_SECONDS,
        "the session of the workstation was read",
        runs,
        partial(output_of, sandbox, "cat", SANDBOX.session_file, SANDBOX.window_marker),
    )
    session_line, _, window_line = written.partition("\n")
    session = json.loads(session_line)
    window = json.loads(window_line) if window_line.strip() else {}
    viewer = asked(
        ANSWER_SECONDS,
        "a link to the workstation was asked for",
        runs,
        partial(sandbox.create_connect_token, port=SANDBOX.viewer_port),
    )
    ends_at = datetime.fromtimestamp(session["ends_at"], UTC)
    return {
        "workstation": name,
        "state": "running",
        "viewer": viewer_link(viewer.url, viewer.token, session["control"]),
        "watch": viewer_link(
            viewer.url, viewer.token, session["watch"], watch_only=True
        ),
        "ends_at": ends_at.isoformat(timespec="seconds"),
        "idle_minutes": session["idle_seconds"] // 60,
        "storage": session["volume"] and MODAL_VOLUME + session["volume"],
        "dollars_per_hour": dollars_per_hour(session),
        "drawn_by": window.get("drawn_by"),
        "renders_on": window.get("renders_on"),
        "stop": f"bcloud down --name {name}",
    }


def dollars_per_hour(session: dict[str, Any]) -> float | None:
    if "cpu" not in session or "memory_mib" not in session:
        return None
    return round(sandbox_hour(session["cpu"], session["memory_mib"]), 2)


def down(name: str = DEFAULT_NAME, app_name: str = APP_NAME) -> dict[str, Any]:
    sandbox = asked(
        ANSWER_SECONDS,
        f"workstation {name} was looked for",
        "Nothing was stopped. Try again.",
        partial(running, app_name, name),
    )
    if sandbox is None:
        return {"workstation": name, "state": "not running"}
    asked(
        ANSWER_SECONDS,
        f"workstation {name} was to be stopped",
        f"It may still run and cost: run `bcloud down --name {name}` again.",
        partial(sandbox.terminate, wait=True),
    )
    return {"workstation": name, "state": "stopped"}


def one_line(error: BaseException) -> str:
    return " ".join(str(error).split()) or type(error).__name__


def report(command: str, work: Callable[[], dict[str, Any]]) -> int:
    try:
        result = work()
    except AuthError as error:
        reason = not_signed_in(error)
    except (WorkstationError, modal.exception.Error, OSError) as error:
        reason = one_line(error)
    else:
        print(json.dumps(result, indent=2))
        return 0
    print(f"bcloud {command}: {reason}", file=sys.stderr)
    return 1


def workstation_name(value: str) -> str:
    if not NAME.fullmatch(value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a name of 1 to {MAX_NAME_LENGTH} letters, digits, "
            "dots, dashes and underscores that neither starts nor ends with a dot"
        )
    return value


def name_file() -> Path:
    return data_folder() / NAME_FILE


def name_of_this_machine() -> str:
    kept = name_file()
    made = NAME_OF_A_MACHINE.format(digits=secrets.token_hex(NAME_HEX_BYTES))
    new = kept.with_name(f"{kept.name}.{made}")
    try:
        if not kept.exists():
            if not token_found():
                raise WorkstationError(no_token())
            kept.parent.mkdir(parents=True, exist_ok=True)
            new.write_text(made + "\n")
            with contextlib.suppress(FileExistsError):
                os.link(new, kept)
            new.unlink()
        name = kept.read_text().strip()
    except OSError as error:
        raise WorkstationError(
            f"The name of this machine's workstation is kept in {kept}, and that "
            f"did not work: {one_line(error)}. Name the workstation with --name or "
            f"${WORKSTATION_VARIABLE}."
        ) from error
    if not NAME.fullmatch(name):
        raise WorkstationError(
            f"{kept} holds {name!r}, which is not a name of a workstation. Delete "
            "the file to have a new name made, or name the workstation with --name "
            f"or ${WORKSTATION_VARIABLE}."
        )
    return name


def kept_name() -> str | None:
    try:
        name = name_file().read_text().strip()
    except OSError:
        return None
    return name if NAME.fullmatch(name) else None


def default_name() -> str:
    return os.environ.get(WORKSTATION_VARIABLE) or name_of_this_machine()


def volume_of_the_storage() -> str | None:
    storage = chosen_storage()
    return storage.volume if isinstance(storage, ModalVolumeStorage) else None


def nothing_to_open(scene: Path | None, project: Path | None) -> str | None:
    if scene is None and project is None:
        return None
    if scene is None:
        return (
            f"{project} was named as the folder of a project, and no scene file "
            "of that project to open."
        )
    if not scene.is_file():
        return f"{scene} is not a file on this machine, so there is no scene to open."
    return None if project is None else no_project_for(scene, project)


def started(
    name: str, scene: Path | None, project: Path | None, open_scene: OpenScene
) -> dict[str, Any]:
    refusal = nothing_to_open(scene, project)
    if refusal:
        raise WorkstationError(f"{refusal} No workstation was started.")
    result = up(name, volume=volume_of_the_storage())
    if scene is not None:
        result["scene"] = open_scene(name, scene, project)
    return result


def run_up(open_scene: OpenScene, options: argparse.Namespace) -> int:
    return report(
        "up",
        lambda: started(
            options.name or default_name(), options.scene, options.project, open_scene
        ),
    )


def run_down(options: argparse.Namespace) -> int:
    return report("down", lambda: down(options.name or default_name()))


def add_commands(commands: Any, open_scene: OpenScene) -> None:
    idle_minutes = IDLE // timedelta(minutes=1)
    lifetime_hours = LIFETIME // timedelta(hours=1)
    up_command = commands.add_parser(
        "up",
        help="start a workstation on Modal: Blender with a window, seen in a browser",
        description=(
            "Start a workstation in the Modal workspace of the token: a sandbox "
            "with Blender on a virtual display. Prints two links that open "
            "Blender's window in a browser tab: viewer, which also takes the mouse "
            "and the keyboard, and watch, which only shows. A workstation that is "
            "already running is not started again; its links are printed anew. It "
            f"ends when nothing has been connected to it for {idle_minutes} "
            f"minutes, {lifetime_hours} hours after its start at the latest, when "
            "Blender quits, and with bcloud down. It costs while it runs."
        ),
    )
    up_command.set_defaults(run=partial(run_up, open_scene))
    up_command.add_argument(
        "--scene",
        type=Path,
        metavar="FILE",
        help=(
            "a .blend file on this machine to open in the workstation, in place of "
            "what is open there. Files it uses from its own folder and the folders "
            "below it, such as textures and linked libraries, are sent with it; "
            "files from anywhere else are not, and the answer names them"
        ),
    )
    up_command.add_argument(
        "--project",
        type=Path,
        metavar="FOLDER",
        help=(
            "the folder of the project the scene of --scene belongs to: the folder "
            "the scene file is in, or one above it. Files the scene uses from that "
            "folder and the folders below it are sent, in place of those from the "
            "scene's own folder only. Nothing from outside it is sent"
        ),
    )
    down_command = commands.add_parser(
        "down",
        help="stop a workstation on Modal",
        description=(
            "Stop a workstation and wait until it has ended. What was not saved "
            "outside it is lost."
        ),
    )
    down_command.set_defaults(run=run_down)
    for command in (up_command, down_command):
        command.add_argument(
            "--name",
            type=workstation_name,
            help=(
                f"name of the workstation (default: ${WORKSTATION_VARIABLE}, then "
                "the name of this machine's workstation: "
                f"{NAME_OF_A_MACHINE.format(digits='<8 hex digits>')}, made the "
                f"first time and kept in {NAME_FILE} in bcloud's data folder, "
                f"${DATA_HOME_VARIABLE}/blendercloud, then "
                "~/.local/share/blendercloud)"
            ),
        )
