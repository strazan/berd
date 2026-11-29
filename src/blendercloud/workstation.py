import argparse
import contextlib
import json
import logging
import os
import re
import secrets
import shlex
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import wait as wait_for
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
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
from blendercloud.backends.modal_backend import JOB_GPU
from blendercloud.backends.modal_prices import (
    sandbox_hour,
    sandbox_hour_every_core_busy,
)
from blendercloud.backends.modal_rate_limit import (
    tell_on_stderr,
    trying_again_when_made_too_fast,
)
from blendercloud.blender_executable import DATA_HOME_VARIABLE, data_folder
from blendercloud.core.blender_lock import PinnedBlender, pinned_blenders
from blendercloud.core.live_blender import PORT_VARIABLE
from blendercloud.core.modal_sign_in import no_token, not_signed_in, token_found
from blendercloud.core.modal_storage import ModalVolumeStorage, volume_named
from blendercloud.core.storage import SEGMENT
from blendercloud.core.storage_setting import MODAL_VOLUME, chosen_storage
from blendercloud.core.time_limit import (
    NOT_ABOUT_WORK_LEFT_BEHIND,
    TookTooLongError,
    within,
)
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
VIEWER_PACKAGES = (
    "novnc",
    "tigervnc-standalone-server",
    "tigervnc-tools",
    "websockify",
)
VIEWER_FILES = "/usr/share/novnc"
GPU = JOB_GPU
GPU_PACKAGES = ("libglu1-mesa", "libxtst6", "libxv1", "xprintidle")
VIRTUALGL = (
    "https://github.com/VirtualGL/virtualgl/releases/download/3.1.5/"
    "virtualgl_3.1.5_amd64.deb"
)
VIRTUALGL_SHA256 = "df3f7788ce41b182a47c0d298e5cd6d2d63579522cb41825970b7726e825485e"
DRAWS_THROUGH_THE_CARD = "vglrun -d egl"
UNUSED_CHECK_SECONDS = 15
DRAWN_BY_THE_CPU = "CPU"
OPTIX = "OPTIX"
VIEWER_PAGE = "vnc.html"
QUALITY_IN_MOTION = 3
SCREEN_SIZE = "1920x1080"
SCREEN_DEPTH = 24
PICTURES_A_SECOND = 30
PASSWORD_LENGTH = 8
CPU_CORES = 2.0
MEMORY_MIB = 4096
LIFETIME = timedelta(hours=8)
IDLE = timedelta(minutes=10)
READY_SECONDS = 120
ANSWER_SECONDS = 60.0
START_SECONDS = 900.0
MACHINE_MINUTES = 10.0
MACHINE_CHECK_SECONDS = 5.0
REQUEST_SECONDS = 1.0
FIRST_WORD_SECONDS = 10.0
NEXT_WORD_SECONDS = 30.0
TOKEN_QUERY = "_modal_connect_token"


class WorkstationError(Exception):
    pass


class NoAnswerError(WorkstationError):
    pass


class NothingLeftError(WorkstationError):
    pass


class NoMachineError(WorkstationError):
    pass


class StartEndedError(WorkstationError):
    pass


class MayStillRunError(WorkstationError):
    pass


class Left(Enum):
    NOTHING_MADE = "nothing was made"
    STOPPED = "what was made is stopped"
    MAY_RUN = "what was made may run"


OpenScene = Callable[[str, Path, Path | None], dict[str, Any]]
WithoutAMachine = Callable[[float | None], object]
BeforeTheAnswer = Callable[[dict[str, Any]], dict[str, Any]]


def fetch_virtualgl() -> str:
    package = "/tmp/virtualgl.deb"
    checksum = shlex.quote(f"{VIRTUALGL_SHA256}  {package}")
    return (
        f"set -eu; curl -fsSL --retry 3 -o {package} {shlex.quote(VIRTUALGL)}; "
        f"echo {checksum} | sha256sum -c -; dpkg -i {package}; rm {package}; "
        "command -v vglrun"
    )


def workstation_image(blender: PinnedBlender, gpu: str | None = None) -> modal.Image:
    pinned = [f"{name}=={version(name)}" for name in SNAPSHOT_TOOLS]
    image = blender_image(blender).apt_install(*VIEWER_PACKAGES).pip_install(*pinned)
    if gpu:
        image = image.apt_install(*GPU_PACKAGES).run_commands(fetch_virtualgl())
    return with_the_package(image)


def built_image(blender: PinnedBlender, gpu: str | None, app: modal.App) -> modal.Image:
    return workstation_image(blender, gpu).build(app)


def staging_prefix(name: str) -> str:
    return f"workstations/{name}/"


@dataclass(frozen=True)
class Machine:
    blender: str = BLENDER
    package: str = "/root/blendercloud"
    session: str = "/run/blendercloud"
    display: int = 1
    screen_port: int = 5900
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

    @property
    def used_marker(self) -> str:
        return f"{self.session}/used"


SANDBOX = Machine()


def session_lines(
    lifetime: timedelta,
    idle: timedelta,
    machine: Machine,
    volume: str | None,
    cpu: float,
    memory: int,
    gpu: str | None,
) -> list[str]:
    ends_at = f"$(( $(date +%s) + {int(lifetime.total_seconds())} ))"
    session = (
        '{"control": "%s", "watch": "%s", "ends_at": %d, "idle_seconds": %d, '
        f'"volume": {json.dumps(volume)}, "cpu": {json.dumps(float(cpu))}, '
        f'"memory_mib": {int(memory)}, "gpu": {json.dumps(gpu)}}}\\n'
    )
    return [
        "set -eu",
        "umask 077",
        f"mkdir -p {shlex.quote(machine.session)}",
        "password() { tr -dc A-Za-z0-9 < /dev/urandom "
        f"| head -c {PASSWORD_LENGTH}; }}",
        "control=$(password)",
        "watch=$(password)",
        f'printf \'{session}\' "$control" "$watch" "{ends_at}" '
        f"{int(idle.total_seconds())} > {shlex.quote(machine.session_file)}",
    ]


def screen_lines(machine: Machine) -> list[str]:
    display = f":{machine.display}"
    passwords = shlex.quote(machine.passwords_file)
    return [
        f'printf \'%s\\n%s\\n\' "$control" "$watch" | tigervncpasswd -f > {passwords}',
        f"Xtigervnc {display} -geometry {SCREEN_SIZE} -depth {SCREEN_DEPTH} "
        f"-rfbport {machine.screen_port} -localhost -SecurityTypes VncAuth "
        f"-PasswordFile {passwords} -AlwaysShared "
        f"-FrameRate {PICTURES_A_SECOND} -nolisten tcp &",
        "screen=$!",
        f"until [ -e /tmp/.X11-unix/X{machine.display} ]; do",
        '  if ! kill -0 "$screen" 2> /dev/null; then wait "$screen" || exit; exit 1; fi',
        "  sleep 0.1",
        "done",
        f"websockify --web {VIEWER_FILES} {machine.viewer_port} "
        f"localhost:{machine.screen_port} > /dev/null 2>&1 &",
        f"export DISPLAY={display} {PORT_VARIABLE}={machine.blender_port}",
    ]


def blender_command(machine: Machine, gpu: str | None = None) -> str:
    scripts = f"{machine.package}/blender_scripts"
    with_the_card = ["--python", f"{scripts}/use_optix.py"] if gpu else []
    return shlex.join(
        [
            machine.blender,
            *with_the_card,
            "--python",
            f"{scripts}/announce_window.py",
            "--python",
            f"{scripts}/python_socket.py",
            "--",
            machine.window_marker,
        ]
    )


def lines_that_end_it_unused(machine: Machine, idle: timedelta) -> list[str]:
    used = shlex.quote(machine.used_marker)
    scenes = shlex.quote(machine.scenes)
    limit = int(idle.total_seconds())
    return [
        "unused_seconds() {",
        f'  if [ -n "$(find {scenes} -cnewer {used} -print -quit 2> /dev/null)" ]',
        f"  then touch {used}; fi",
        "  input=$(xprintidle) || return 1",
        f"  marked=$(stat -c %Y {used}) || return 1",
        "  input=$(( input / 1000 ))",
        "  calls=$(( $(date +%s) - marked ))",
        "  echo $(( input < calls ? input : calls ))",
        "}",
        "(",
        f"  while sleep {UNUSED_CHECK_SECONDS}; do",
        f"    unused=$(unused_seconds) || unused={limit}",
        f'    if [ "$unused" -ge {limit} ]; then',
        f'      echo "Nobody has used this workstation for {limit} seconds: it ends."',
        '      kill "$blender"',
        "      exit",
        "    fi",
        "  done",
        ") &",
    ]


def blender_lines(machine: Machine, idle: timedelta, gpu: str | None) -> list[str]:
    blender = blender_command(machine, gpu)
    if not gpu:
        return [f"exec {blender}"]
    return [
        f": > {shlex.quote(machine.used_marker)}",
        f"{DRAWS_THROUGH_THE_CARD} {blender} &",
        "blender=$!",
        *lines_that_end_it_unused(machine, idle),
        'wait "$blender"',
    ]


def start_command(
    lifetime: timedelta,
    idle: timedelta,
    machine: Machine = SANDBOX,
    *,
    volume: str | None = None,
    cpu: float = CPU_CORES,
    memory: int = MEMORY_MIB,
    gpu: str | None = None,
) -> str:
    return "\n".join(
        [
            *session_lines(lifetime, idle, machine, volume, cpu, memory, gpu),
            *screen_lines(machine),
            *blender_lines(machine, idle, gpu),
        ]
    )


def ready_check(machine: Machine = SANDBOX) -> str:
    return (
        f"test -e {shlex.quote(machine.window_marker)} "
        f"&& echo > /dev/tcp/localhost/{machine.viewer_port} "
        f"&& echo > /dev/tcp/localhost/{machine.blender_port}"
    )


def viewer_link(url: str, token: str, password: str, watch_only: bool = False) -> str:
    settings = {
        "autoconnect": "1",
        "resize": "scale",
        "quality": str(QUALITY_IN_MOTION),
    }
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
    gpu: str | None = None,
    image_is_built: Callable[[], object] | None = None,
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
    command = start_command(
        lifetime, idle, volume=volume, cpu=cpu, memory=memory, gpu=gpu
    )
    image = built_image(blender, gpu, app)
    if image_is_built is not None:
        image_is_built()
    return modal.Sandbox.create(
        "bash",
        "-c",
        command,
        app=app,
        name=name,
        image=image,
        cpu=cpu,
        memory=memory,
        timeout=int(lifetime.total_seconds()),
        idle_timeout=int(idle.total_seconds()),
        readiness_probe=modal.Probe.with_exec("bash", "-c", ready_check()),
        volumes=volumes,
        **({"gpu": gpu} if gpu else {}),
    )


def in_the_background[Result](work: Callable[[], Result]) -> Future[Result]:
    outcome: Future[Result] = Future()

    def run() -> None:
        try:
            outcome.set_result(work())
        except BaseException as error:
            outcome.set_exception(error)

    threading.Thread(target=run, daemon=True).start()
    return outcome


def no_answer(seconds: float, what: str, then: str) -> NoAnswerError:
    said = f"Modal did not answer within {seconds:g} seconds when {what}. {then}"
    return NoAnswerError(said.strip())


def asked[Answer](
    seconds: float, what: str, then: str, work: Callable[[], Answer]
) -> Answer:
    try:
        return within(seconds, work)
    except TookTooLongError as error:
        raise no_answer(seconds, what, then) from error


def machine_with(gpu: str | None) -> str:
    return f"machine with an {gpu}" if gpu else "machine"


def waits_for_a_machine(name: str, gpu: str | None) -> str:
    return (
        f"Modal has no {machine_with(gpu)} for workstation {name} yet. The start "
        "waits for one, which costs nothing, and gives up after "
        f"{MACHINE_MINUTES:g} minutes."
    )


@dataclass
class ToldOfTheWait:
    name: str
    gpu: str | None
    tell: Callable[[str], object] = tell_on_stderr
    next_word: float | None = None

    def __call__(self, seconds: float | None) -> None:
        if seconds is None:
            if self.next_word is not None:
                self.tell(
                    f"Workstation {self.name} has a {machine_with(self.gpu)} now."
                )
        elif self.next_word is None:
            if seconds >= FIRST_WORD_SECONDS:
                self.tell(f"{waits_for_a_machine(self.name, self.gpu)} Ctrl-C ends it.")
                self.next_word = NEXT_WORD_SECONDS
        elif seconds >= self.next_word:
            self.tell(
                f"Workstation {self.name} has waited {seconds:.0f} seconds for a "
                f"{machine_with(self.gpu)}."
            )
            self.next_word = (seconds // NEXT_WORD_SECONDS + 1) * NEXT_WORD_SECONDS


def no_machine(name: str, gpu: str | None) -> str:
    return (
        f"Workstation {name} never started: Modal had no {machine_with(gpu)} for it "
        f"within {MACHINE_MINUTES:g} minutes"
    )


def never_started(name: str, gpu: str | None) -> WorkstationError:
    return WorkstationError(
        f"{no_machine(name, gpu)}, so the start was stopped. Nothing runs and "
        "nothing costs. Try again later"
        f"{', or start it without a GPU' if gpu else ''}."
    )


def looked_for(app_name: str, name: str) -> modal.Sandbox | None:
    with contextlib.suppress(TookTooLongError, modal.exception.Error):
        return within(MACHINE_CHECK_SECONDS, partial(running, app_name, name))
    return None


@dataclass
class Begun:
    ended: threading.Event = field(default_factory=threading.Event)
    asked_modal_at: float | None = None
    under_way: Future[modal.Sandbox] | None = None
    sandbox: modal.Sandbox | None = None

    def asks_modal(self) -> None:
        self.asked_modal_at = time.monotonic()
        if self.ended.is_set():
            raise StartEndedError("The start ended before Modal was asked.")


def given_a_machine(
    app_name: str,
    name: str,
    gpu: str | None,
    start: Callable[[Callable[[], object]], modal.Sandbox],
    without_a_machine: WithoutAMachine,
    begun: Begun,
) -> modal.Sandbox:
    began = time.monotonic()
    under_way = begun.under_way = in_the_background(lambda: start(begun.asks_modal))

    def since_and_limit() -> tuple[float, float]:
        if gpu and begun.asked_modal_at is not None:
            return begun.asked_modal_at, MACHINE_MINUTES * 60
        return began, START_SECONDS

    while True:
        since, limit = since_and_limit()
        left = since + limit - time.monotonic()
        wait_for([under_way], timeout=max(0.0, min(MACHINE_CHECK_SECONDS, left)))
        if under_way.done():
            try:
                sandbox = under_way.result()
            except ConflictError as error:
                if begun.sandbox is None:
                    raise
                raise NothingLeftError(
                    f"Workstation {name} ended before Modal had a "
                    f"{machine_with(gpu)} for it: {one_line(error)}"
                ) from error
            if begun.sandbox is not None:
                without_a_machine(None)
            return sandbox
        if begun.ended.is_set():
            raise StartEndedError(f"The start of workstation {name} was stopped.")
        since, limit = since_and_limit()
        waits_for_its_machine = bool(gpu) and begun.asked_modal_at is not None
        if waits_for_its_machine and begun.sandbox is None:
            begun.sandbox = looked_for(app_name, name)
        waited = time.monotonic() - since
        if waited >= limit:
            if waits_for_its_machine and begun.sandbox is not None:
                raise NoMachineError(f"{no_machine(name, gpu)}.")
            raise no_answer(limit, f"workstation {name} was to be started", "")
        if waits_for_its_machine and begun.sandbox is not None:
            without_a_machine(waited)


def made_by(
    app_name: str, name: str, under_way: Future[modal.Sandbox]
) -> modal.Sandbox | None:
    wait_for([under_way], timeout=REQUEST_SECONDS)
    gives_up = time.monotonic() + MACHINE_CHECK_SECONDS
    while not under_way.done():
        found = looked_for(app_name, name)
        if found is not None:
            return found
        if time.monotonic() >= gives_up:
            raise TookTooLongError("the workstation is not under its name yet")
        wait_for([under_way], timeout=REQUEST_SECONDS)
    error = under_way.exception()
    if error is None:
        return under_way.result()
    if isinstance(error, AlreadyExistsError | StartEndedError):
        return None
    return within(MACHINE_CHECK_SECONDS, partial(running, app_name, name))


def left_at_modal(app_name: str, name: str, begun: Begun) -> Left:
    begun.ended.set()
    logging.getLogger("asyncio").addFilter(NOT_ABOUT_WORK_LEFT_BEHIND)
    if begun.asked_modal_at is None or begun.under_way is None:
        return Left.NOTHING_MADE
    try:
        sandbox = begun.sandbox or made_by(app_name, name, begun.under_way)
        if sandbox is None:
            return Left.NOTHING_MADE
        within(ANSWER_SECONDS, partial(sandbox.terminate, wait=True))
    except (TookTooLongError, modal.exception.Error):
        return Left.MAY_RUN
    return Left.STOPPED


def ended_before_its_answer(
    app_name: str, name: str, gpu: str | None, begun: Begun, error: BaseException
) -> BaseException:
    left = left_at_modal(app_name, name, begun)
    may_run = (
        "The workstation may still start or run, and then it costs: stop it with "
        f"`bcloud down --name {name}`."
    )
    nothing_runs = "Nothing runs and nothing costs."
    if isinstance(error, KeyboardInterrupt | StartEndedError):
        by_ctrl_c = " at Ctrl-C" if isinstance(error, KeyboardInterrupt) else ""
        stopped = f"The start of workstation {name} was stopped{by_ctrl_c}."
        if left is Left.MAY_RUN:
            return MayStillRunError(f"{stopped} {may_run}")
        return StartEndedError(f"{stopped} {nothing_runs}")
    if isinstance(error, NoMachineError):
        if left is Left.MAY_RUN:
            return MayStillRunError(f"{error} {may_run}")
        return never_started(name, gpu)
    if left is Left.MAY_RUN:
        return MayStillRunError(f"{one_line(error)} {may_run}")
    if left is Left.STOPPED:
        return WorkstationError(
            f"{one_line(error)} The workstation was stopped, so nothing runs and "
            "nothing costs."
        )
    if isinstance(error, NoAnswerError):
        return WorkstationError(f"{error} Nothing was started. Try again.")
    return error


def started_now(
    app_name: str,
    name: str,
    gpu: str | None,
    ready_seconds: int,
    start: Callable[[Callable[[], object]], modal.Sandbox],
    without_a_machine: WithoutAMachine,
    begun: Begun,
    before_the_answer: BeforeTheAnswer | None,
) -> dict[str, Any]:
    try:
        stopped = StartEndedError(f"The start of workstation {name} was stopped.")
        begun.sandbox = given_a_machine(
            app_name, name, gpu, start, without_a_machine, begun
        )
        if begun.ended.is_set():
            raise stopped
        answer = answer_of(name, begun.sandbox, gpu, ready_seconds, "", True)
        if before_the_answer is not None:
            answer = before_the_answer(answer)
        if begun.ended.is_set():
            raise stopped
        return answer
    except AuthError:
        raise
    except NothingLeftError as error:
        if not begun.ended.is_set():
            raise
        raise ended_before_its_answer(app_name, name, gpu, begun, stopped) from error
    except (KeyboardInterrupt, Exception) as error:
        ended = ended_before_its_answer(app_name, name, gpu, begun, error)
        if ended is error:
            raise
        raise ended from (None if isinstance(error, KeyboardInterrupt) else error)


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
    gpu: str | None = None,
    without_a_machine: WithoutAMachine | None = None,
    ended: threading.Event | None = None,
    before_the_answer: BeforeTheAnswer | None = None,
) -> dict[str, Any]:
    commands = (
        f"run `bcloud up --name {name}` again for its links, or "
        f"`bcloud down --name {name}` to stop it."
    )
    runs = f"Workstation {name} runs and costs until it ends: {commands}"
    found = asked(
        ANSWER_SECONDS,
        f"workstation {name} was looked for",
        "Nothing was started. Try again.",
        partial(running, app_name, name),
    )
    if found is None:
        try:
            return started_now(
                app_name,
                name,
                gpu,
                ready_seconds,
                partial(
                    start, app_name, name, cpu, memory, lifetime, idle, volume, gpu
                ),
                without_a_machine or ToldOfTheWait(name, gpu),
                Begun(ended or threading.Event()),
                before_the_answer,
            )
        except AlreadyExistsError:
            found = asked(
                ANSWER_SECONDS,
                f"workstation {name} was looked for",
                "Nothing was started. Try again.",
                partial(modal.Sandbox.from_name, app_name, name),
            )
    answer = answer_of(name, found, gpu, ready_seconds, runs, started_now=False)
    return before_the_answer(answer) if before_the_answer is not None else answer


def answer_of(
    name: str,
    sandbox: modal.Sandbox,
    gpu: str | None,
    ready_seconds: int,
    runs: str,
    started_now: bool,
) -> dict[str, Any]:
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
        still_runs = status is None
        window_did_not_open = still_runs and isinstance(
            error, modal.exception.TimeoutError
        )
        if window_did_not_open:
            what = (
                "the workstation was to be stopped, because Blender did not open "
                "its window"
            )
        else:
            what = "the end of the workstation was waited for"
        if still_runs:
            asked(ANSWER_SECONDS, what, runs, partial(sandbox.terminate, wait=True))
        if window_did_not_open:
            raise NothingLeftError(
                f"Blender did not open its window in workstation {name} within "
                f"{ready_seconds} seconds, so the workstation was stopped. {output}"
            ) from error
        raise NothingLeftError(
            f"Workstation {name} ended before its viewer was ready. {output}"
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
    given = session.get("gpu")
    if gpu and not given:
        raise WorkstationError(
            f"Workstation {name} runs without a GPU, and a workstation that runs "
            f"is not given one. Stop it with `bcloud down --name {name}` and start "
            "it again with a GPU. What is open in it is lost by that: save a "
            "snapshot first."
        )
    idle_card = card_left_idle(given, window)
    if idle_card and started_now:
        output = asked(
            ANSWER_SECONDS,
            "the workstation was to be stopped, because Blender does not use its GPU",
            runs,
            partial(stopped, sandbox),
        )
        raise NothingLeftError(
            f"{idle_card} The workstation was stopped, so it costs no more. {output}"
        )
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
        "gpu": given,
        "dollars_per_hour": dollars_per_hour(session),
        "dollars_per_hour_every_core_busy": dollars_per_hour_every_core_busy(session),
        "drawn_by": window.get("drawn_by"),
        "renders_on": window.get("renders_on"),
        "note": idle_card,
        "stop": f"bcloud down --name {name}",
    }


def stopped(sandbox: modal.Sandbox) -> str:
    sandbox.terminate(wait=True)
    return f"Its output is at {sandbox.get_dashboard_url()}."


def card_left_idle(gpu: str | None, window: dict[str, Any]) -> str | None:
    drawn_by, renders_on = window.get("drawn_by"), window.get("renders_on")
    left_idle = []
    if drawn_by and drawn_by["type"] == DRAWN_BY_THE_CPU:
        left_idle.append(
            f"Blender draws its window in software, with {drawn_by['name']}"
        )
    if renders_on is not None and OPTIX not in {on["type"] for on in renders_on}:
        names = ", ".join(on["name"] for on in renders_on) or "nothing"
        left_idle.append(f"Cycles finds no OptiX device and renders on {names}")
    if not gpu or not left_idle:
        return None
    return (
        f"The workstation has a GPU, {gpu}, and {' and '.join(left_idle)}: it pays "
        "for a card that does not do that work."
    )


HourOfASandbox = Callable[[float, int, str | None], float]


def dollars_of(session: dict[str, Any], hour: HourOfASandbox) -> float | None:
    if "cpu" not in session or "memory_mib" not in session:
        return None
    return round(hour(session["cpu"], session["memory_mib"], session.get("gpu")), 2)


def dollars_per_hour(session: dict[str, Any]) -> float | None:
    return dollars_of(session, sandbox_hour)


def dollars_per_hour_every_core_busy(session: dict[str, Any]) -> float | None:
    return dollars_of(session, sandbox_hour_every_core_busy)


def an_hour_costs(gpu: str | None = None) -> str:
    at_rest = sandbox_hour(CPU_CORES, MEMORY_MIB, gpu)
    every_core_busy = sandbox_hour_every_core_busy(CPU_CORES, MEMORY_MIB, gpu)
    return f"${at_rest:.2f} an hour at rest and ${every_core_busy:.2f} with every core busy"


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
    name: str,
    scene: Path | None,
    project: Path | None,
    open_scene: OpenScene,
    gpu: bool = False,
    without_a_machine: WithoutAMachine | None = None,
    ended: threading.Event | None = None,
) -> dict[str, Any]:
    refusal = nothing_to_open(scene, project)
    if refusal:
        raise WorkstationError(f"{refusal} No workstation was started.")
    options: dict[str, Any] = {"gpu": GPU} if gpu else {}
    if without_a_machine is not None:
        options["without_a_machine"] = without_a_machine
    if ended is not None:
        options["ended"] = ended
    if scene is not None:
        options["before_the_answer"] = lambda answer: (
            answer | {"scene": open_scene(name, scene, project)}
        )
    return up(name, volume=volume_of_the_storage(), **options)


def run_up(open_scene: OpenScene, options: argparse.Namespace) -> int:
    return report(
        "up",
        lambda: started(
            options.name or default_name(),
            options.scene,
            options.project,
            open_scene,
            options.gpu,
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
            "already running is not started again; its links are printed anew. "
            "With --gpu, while Modal has no machine with the card, the start waits "
            f"and says so on stderr, and gives up after {MACHINE_MINUTES:g} minutes. "
            "A start that ends before its answer, at Ctrl-C, at a limit or by an "
            "error, stops the workstation it was starting and says so. It "
            f"ends when nothing has been connected to it for {idle_minutes} "
            f"minutes, {lifetime_hours} hours after its start at the latest, when "
            "Blender quits, and with bcloud down. It costs while it runs: about "
            f"{an_hour_costs()}."
        ),
    )
    up_command.set_defaults(run=partial(run_up, open_scene))
    up_command.add_argument(
        "--gpu",
        action="store_true",
        help=(
            f"start the workstation with a GPU, an {GPU}, so that Blender draws "
            "its window with the card and Cycles renders with OptiX. It costs "
            f"about {an_hour_costs(GPU)}, and it also ends when "
            f"nobody has used it for {idle_minutes} minutes although a viewer is "
            "open: used means the mouse or a key in the viewer, a look, Python "
            "or a snapshot through bcloud, or files of a scene that arrive "
            "(default: no GPU)"
        ),
    )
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
