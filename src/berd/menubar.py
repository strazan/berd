import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import modal
from modal.exception import AuthError

from berd import job_list, operations, spend, what_runs
from berd.backends.modal_jobs import named
from berd.core.job import JobError, JobState
from berd.core.modal_sign_in import in_the_config, not_signed_in
from berd.core.storage import Storage
from berd.core.storage_setting import MODAL_VOLUME, STORAGE_VARIABLE, chosen_storage
from berd.operations import OperationError
from berd.scene_render import costing, lasting
from berd.workstation import WorkstationError, one_line

PLUGIN_NAME = "berd.{every}.sh"
EVERY = ("30s", "1m", "5m")
DEFAULT_EVERY = "1m"
SWIFTBAR_DOMAIN = "com.ameba.SwiftBar"
SWIFTBAR_FOLDER_KEY = "PluginDirectory"
DEFAULTS_SECONDS = 10
MACOS = "darwin"
TITLE = "berd"
NOT_READ = "?"
SEPARATOR = "---"
IN_A_SUBMENU = "--"
RECENT_JOBS = 5
USAGE_PAGE = "https://modal.com/settings/usage"
IN_THE_BACKGROUND = "terminal=false"
THEN_READ_AGAIN = "refresh=true"
NO_SWIFTBAR_FOLDER = (
    "SwiftBar has no plugin folder yet. SwiftBar is a menu bar program for "
    "macOS: `brew install swiftbar` installs it, and at its first start it asks "
    "for the folder of its plugins. Start it once, then run this again, or name "
    "the folder with --folder."
)
NOT_MACOS = (
    "SwiftBar is a menu bar program for macOS, and this machine runs another "
    "system. A program that runs BitBar plugins takes the same file: name the "
    "folder of its plugins with --folder, as ~/.config/argos for Argos on GNOME."
)
TOKEN_NOT_IN_THE_CONFIG = (
    "The menu bar does not have the variables of this shell. It finds the Modal "
    "token in Modal's config only: `berd setup --store-token` stores it there."
)
COULD_NOT_BE_READ = (
    AuthError,
    OperationError,
    WorkstationError,
    JobError,
    OSError,
    modal.exception.Error,
)

Read = dict[str, Any] | str


class MenuBarError(Exception):
    pass


def berd_of_this_install() -> Path:
    beside_python = Path(sys.executable).with_name("berd")
    if beside_python.is_file():
        return beside_python
    on_the_path = shutil.which("berd")
    if on_the_path is None:
        raise MenuBarError(
            "The command berd was not found beside the Python that runs it nor "
            "on PATH, so the plugin would have nothing to call."
        )
    return Path(on_the_path).absolute()


def plugin_text(berd: Path, storage_setting: str | None) -> str:
    settings = (
        f"{STORAGE_VARIABLE}={shlex.quote(storage_setting)} " if storage_setting else ""
    )
    return f"#!/bin/sh\n{settings}exec {shlex.quote(str(berd))} menubar lines\n"


def storage_of_this_shell() -> str | None:
    setting = os.environ.get(STORAGE_VARIABLE)
    if not setting or setting.startswith(MODAL_VOLUME):
        return setting or None
    return str(Path(setting).expanduser().absolute())


def swiftbar_folder() -> Path:
    if sys.platform != MACOS:
        raise MenuBarError(NOT_MACOS)
    try:
        asked = subprocess.run(
            ["defaults", "read", SWIFTBAR_DOMAIN, SWIFTBAR_FOLDER_KEY],
            capture_output=True,
            text=True,
            timeout=DEFAULTS_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MenuBarError(NO_SWIFTBAR_FOLDER) from error
    folder = asked.stdout.strip()
    if asked.returncode != 0 or not folder:
        raise MenuBarError(NO_SWIFTBAR_FOLDER)
    return Path(folder).expanduser()


def install(folder: Path | None = None, every: str = DEFAULT_EVERY) -> dict[str, Any]:
    folder = folder.expanduser() if folder else swiftbar_folder()
    if not folder.is_dir():
        raise MenuBarError(
            f"{folder} is not a folder, so the plugin was not written. Make the "
            "folder, or name the folder of the plugins with --folder."
        )
    berd = berd_of_this_install()
    storage_setting = storage_of_this_shell()
    for earlier in folder.glob(PLUGIN_NAME.format(every="*")):
        earlier.unlink()
    plugin = folder / PLUGIN_NAME.format(every=every)
    plugin.write_text(plugin_text(berd, storage_setting))
    plugin.chmod(0o755)
    return {
        "plugin": str(plugin),
        "calls": str(berd),
        "every": every,
        "storage": storage_setting,
        "note": None if in_the_config() else TOKEN_NOT_IN_THE_CONFIG,
        "remove": f"rm {shlex.quote(str(plugin))}",
    }


def open_video(storage: Storage, job_id: str) -> dict[str, Any]:
    link = operations.fetch_video(storage, job_id)["link"]
    webbrowser.open(link)
    return {"job_id": job_id, "opened": link}


def read(work: Callable[[], dict[str, Any]]) -> Read:
    try:
        return work()
    except AuthError as error:
        return not_signed_in(error)
    except Exception as error:
        return one_line(error)


def menu(storage: Storage, berd: Path, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(UTC)
    with ThreadPoolExecutor(3) as readers:
        running = readers.submit(read, what_runs.what_runs)
        spent = readers.submit(
            read, lambda: spend.spend(storage, spend.THIS_MONTH, now)
        )
        recent = readers.submit(read, lambda: job_list.jobs(storage, RECENT_JOBS))
    return lines(
        running.result(), spent.result(), recent.result(), berd, named(storage), now
    )


def in_a_line(text: object) -> str:
    return " ".join(str(text).split()).replace("|", "/")


def value(text: object) -> str:
    said = str(text)
    return f'"{said}"' if any(letter.isspace() for letter in said) else said


def runs(berd: Path, *arguments: object, then_read_again: bool = True) -> str:
    parameters = [
        f"param{number}={value(argument)}"
        for number, argument in enumerate(arguments, start=1)
    ]
    after = [IN_THE_BACKGROUND, *([THEN_READ_AGAIN] if then_read_again else [])]
    return " ".join([f"bash={value(berd)}", *parameters, *after])


def not_read(what: str, why: object) -> list[str]:
    return [f"{what} could not be read", f"{IN_A_SUBMENU}{in_a_line(why)}"]


def title(running: Read) -> str:
    if isinstance(running, str):
        return f"{TITLE} {NOT_READ}"
    if running["nothing_runs"]:
        return TITLE
    count = sum(
        len(running[kind]) for kind in ("jobs", "jobs_not_read", "workstations")
    )
    a_minute = running["dollars_per_minute_at_most"]
    return f"{TITLE} {count} · ${a_minute:.2f}/min"


def of_a_job_that_runs(job: dict[str, Any]) -> str:
    said = [f"{job['frames_done']} of {job['frames_total']} frames"]
    if job["state"] != JobState.RENDERING:
        said = [job["state"]]
    elif job["seconds_left"] is not None:
        said.append(f"about {lasting(job['seconds_left'])} left")
    if job["counted_cost"] is not None and job["max_cost"] is not None:
        said.append(
            f"{costing(job['counted_cost'])} of {costing(job['max_cost'])} at most"
        )
    return f"Job {job['job_id']}: {', '.join(said)}"


def of_a_workstation(found: dict[str, Any]) -> str:
    if found["state"] != what_runs.RUNNING_WORKSTATION:
        return "A workstation is starting"
    name = found["workstation"] or found["sandbox_id"]
    at_rest, busy = found["dollars_per_hour"], found["dollars_per_hour_every_core_busy"]
    said = []
    if at_rest is not None and busy is not None:
        said.append(f"{costing(at_rest)} to {costing(busy)} an hour")
    if found["gpu"]:
        said.append(f"with an {found['gpu']}")
    ends = datetime.fromisoformat(found["ends_at"])
    said.append(f"ends at {ends:%H:%M} UTC")
    return f"Workstation {name}: {', '.join(said)}"


def what_runs_now(running: Read, berd: Path) -> list[str]:
    if isinstance(running, str):
        return not_read("What runs on Modal", running)
    if running["nothing_runs"]:
        return ["Nothing runs on Modal"]
    a_minute = costing(running["dollars_per_minute_at_most"])
    said = [f"Running on Modal, at most {a_minute} a minute"]
    for job in running["jobs"]:
        said.append(of_a_job_that_runs(job))
        cancel = runs(berd, "cancel", job["job_id"], "--storage", job["storage"])
        said.append(f"{IN_A_SUBMENU}Cancel job {job['job_id']} | {cancel}")
    for job in running["jobs_not_read"]:
        said += not_read(f"Job {job['job_id']}", job["why"])
    for found in running["workstations"]:
        said.append(of_a_workstation(found))
        if found["workstation"]:
            stop = runs(berd, "down", "--name", found["workstation"])
            said.append(
                f"{IN_A_SUBMENU}Stop workstation {found['workstation']} | {stop}"
            )
    jobs = len(running["jobs"]) + len(running["jobs_not_read"])
    workstations = len(running["workstations"])
    said.append("Stop everything on Modal")
    said.append(
        f"{IN_A_SUBMENU}Cancel {counted(jobs, 'job')} and stop "
        f"{counted(workstations, 'workstation')} | {runs(berd, 'stop', '--all')}"
    )
    return said


def counted(count: int, name: str) -> str:
    return f"{count} {name}{'' if count == 1 else 's'}"


def what_was_spent(spent: Read, now: datetime) -> list[str]:
    if isinstance(spent, str):
        return not_read("What was spent", spent)
    said = []
    billed = spent["billed_by_modal"]
    if billed is None:
        said += not_read("Modal's bill", spent["not_billed_why"])
    else:
        today = now.astimezone(UTC).date().isoformat()
        of_today = sum(
            day[spend.JOBS] + day[spend.WORKSTATIONS]
            for day in billed["by_day"]
            if day["day"] == today
        )
        of_the_month = billed[spend.JOBS] + billed[spend.WORKSTATIONS]
        said.append(f"Today: {costing(of_today)} billed by Modal")
        said.append(f"This month: {costing(of_the_month)} billed by Modal")
    ended = spent["counted_by_berd"]
    if ended["jobs"]:
        said.append(
            f"{counted(ended['jobs'], 'job')} ended this month, counted at "
            f"{costing(ended['cost'])} at most"
        )
    said.append(f"Open Modal's usage page | href={USAGE_PAGE}")
    return said


def last_jobs(recent: Read, berd: Path, storage: str) -> list[str]:
    if isinstance(recent, str):
        return not_read("The jobs", recent)
    if not recent["jobs"]:
        return [f"No job in {in_a_line(storage)}"]
    said = ["Last jobs"]
    for job in recent["jobs"]:
        about = [job["state"]]
        if job["state"] != JobState.DONE:
            about.append(f"{job['frames_done']} of {job['frames_total']} frames")
        if job["counted_cost"] is not None:
            about.append(f"{costing(job['counted_cost'])} at most")
        said.append(f"{job['job_id']}: {', '.join(about)}")
        if job["state"] == JobState.DONE:
            shown = runs(
                berd,
                "menubar",
                "open",
                job["job_id"],
                "--storage",
                storage,
                then_read_again=False,
            )
            said.append(f"{IN_A_SUBMENU}Open the video | {shown}")
    return said


def lines(
    running: Read, spent: Read, recent: Read, berd: Path, storage: str, now: datetime
) -> list[str]:
    return [
        title(running),
        SEPARATOR,
        *what_runs_now(running, berd),
        SEPARATOR,
        *what_was_spent(spent, now),
        SEPARATOR,
        *last_jobs(recent, berd, storage),
        SEPARATOR,
        f"Refresh | {THEN_READ_AGAIN}",
    ]


def report(name: str, work: Callable[[], dict[str, Any]]) -> int:
    try:
        result = work()
    except AuthError as error:
        reason = not_signed_in(error)
    except (MenuBarError, *COULD_NOT_BE_READ) as error:
        reason = one_line(error)
    else:
        print(json.dumps(result, indent=2))
        return 0
    print(f"berd menubar {name}: {reason}", file=sys.stderr)
    return 1


def run_install(options: argparse.Namespace) -> int:
    return report("install", lambda: install(options.folder, options.every))


def run_lines(options: argparse.Namespace) -> int:
    try:
        shown = menu(chosen_storage(options.storage), berd_of_this_install())
    except (MenuBarError, *COULD_NOT_BE_READ) as error:
        shown = [f"{TITLE} {NOT_READ}", SEPARATOR, *not_read("The menu", error)]
    print("\n".join(shown))
    return 0


def run_open(options: argparse.Namespace) -> int:
    storage = chosen_storage(options.storage)
    return report("open", lambda: open_video(storage, options.job))


def storage_option(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--storage",
        metavar="STORAGE",
        help=(
            "storage of the jobs: a folder, or modal://NAME for the Modal Volume "
            f"NAME (default: ${STORAGE_VARIABLE}, then as the other commands)"
        ),
    )


def add_command(commands: Any) -> None:
    menubar = commands.add_parser(
        "menubar", help="show what runs and what was spent in the menu bar"
    )
    menubar_commands = menubar.add_subparsers(metavar="command", required=True)
    command = menubar_commands.add_parser(
        "install",
        help="write the plugin that shows berd in the menu bar, for SwiftBar",
        description=(
            "Write a plugin for SwiftBar, a menu bar program for macOS, into the "
            "folder of its plugins. The plugin is a script of two lines that "
            "calls `berd menubar lines` of this install by its full path, with "
            f"the ${STORAGE_VARIABLE} of this shell when it is set: a program "
            "that starts at login has neither the PATH nor the variables of a "
            "shell. It keeps no token: the menu bar finds the Modal token in "
            "Modal's config. Prints plugin, the file it wrote, calls, every, "
            "storage, note and remove, the command that takes it out again. An "
            "earlier plugin of berd in the folder is replaced. A program that "
            "runs BitBar plugins on another system takes the same file."
        ),
    )
    command.add_argument(
        "--folder",
        type=Path,
        metavar="FOLDER",
        help=(
            "the folder of the plugins (default: the one SwiftBar is set to, "
            "which it asks for at its first start)"
        ),
    )
    command.add_argument(
        "--every",
        choices=EVERY,
        default=DEFAULT_EVERY,
        help=f"how often the menu is read again (default: {DEFAULT_EVERY})",
    )
    command.set_defaults(run=run_install)
    command = menubar_commands.add_parser(
        "lines",
        help="print the menu as the lines a BitBar plugin prints",
        description=(
            "Print what the menu bar shows, as the lines a plugin for SwiftBar "
            "or BitBar prints: first the title, which is berd, with how many "
            "things run on Modal and what they cost a minute at the most while "
            "something runs. Then what runs, as `berd running` tells it, with a "
            "way to cancel each job, to stop each workstation and to stop "
            "everything; what Modal billed today and this month, as `berd "
            "cost` tells it; and the last jobs of the storage, as `berd jobs` "
            "tells them, with a way to open the video of each that is done. "
            "What could not be read is a line that says why, and the command "
            "exits 0, so that the menu stays."
        ),
    )
    storage_option(command)
    command.set_defaults(run=run_lines)
    command = menubar_commands.add_parser(
        "open",
        help="open the video of a job in the browser",
        description=(
            "Open the video of a job that is done with the program the local "
            "machine opens its link with, a browser for a job on Modal. Prints "
            "job_id and opened, the link."
        ),
    )
    command.add_argument("job", help="job id")
    storage_option(command)
    command.set_defaults(run=run_open)
