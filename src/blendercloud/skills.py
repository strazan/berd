import argparse
import hashlib
import io
import json
import shutil
import stat
import sys
import uuid
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from blendercloud.ai_clients import has_claude_desktop

SKILL_FILE = "SKILL.md"
CLAUDE_CODE_RULE = ".md"
CURSOR_RULE = ".mdc"
ZIP_FOLDER = "blendercloud-skills"
RECORD = Path(".config", "blendercloud", "skills.json")
ZIP_TIME = (1980, 1, 1, 0, 0, 0)
ZIP_MODE = stat.S_IFREG | 0o644
ZIP_SYSTEM_UNIX = 3
WROTE = "Wrote"
UPDATED = "Updated"
REPLACED = "Replaced"
UNCHANGED = "Unchanged"
KEPT = "Kept"
WRITES = (WROTE, UPDATED, REPLACED)
NO_CLAUDE_DESKTOP = (
    "No Claude Desktop was found on this machine: the zip files in {folder} are "
    "for one that is installed later."
)


def shipped() -> Traversable:
    return files("blendercloud") / "agent"


def entries(folder: Traversable) -> list[Traversable]:
    listed = (entry for entry in folder.iterdir() if not entry.name.startswith("."))
    return sorted(listed, key=lambda entry: entry.name)


def files_under(folder: Traversable, prefix: str = "") -> Iterator[tuple[str, bytes]]:
    for entry in entries(folder):
        if entry.is_dir():
            yield from files_under(entry, f"{prefix}{entry.name}/")
        else:
            yield f"{prefix}{entry.name}", entry.read_bytes()


def skills() -> dict[str, dict[str, bytes]]:
    return {
        entry.name: dict(files_under(entry))
        for entry in entries(shipped())
        if entry.is_dir() and (entry / SKILL_FILE).is_file()
    }


def rules(suffix: str) -> dict[str, bytes]:
    return {
        entry.name: entry.read_bytes()
        for entry in entries(shipped())
        if entry.is_file() and entry.name.endswith(suffix)
    }


def zipped(name: str, contents: Mapping[str, bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for path, content in sorted(contents.items()):
            entry = zipfile.ZipInfo(f"{name}/{path}", date_time=ZIP_TIME)
            entry.create_system = ZIP_SYSTEM_UNIX
            entry.external_attr = ZIP_MODE << 16
            archive.writestr(entry, content)
    return data.getvalue()


def has_claude_code(home: Path) -> bool:
    return shutil.which("claude") is not None or (home / ".claude").is_dir()


def wanted_files(
    home: Path, projects: Sequence[Path], claude_code: bool
) -> dict[Path, bytes]:
    folders = [home / ".cursor" / "skills"]
    if claude_code:
        folders.append(home / ".claude" / "skills")
    wanted = {
        folder / name / path: content
        for folder in folders
        for name, contents in skills().items()
        for path, content in contents.items()
    }
    if claude_code:
        for name, content in rules(CLAUDE_CODE_RULE).items():
            wanted[home / ".claude" / "rules" / name] = content
    for project in projects:
        for name, content in rules(CURSOR_RULE).items():
            wanted[project / ".cursor" / "rules" / name] = content
    for name, contents in skills().items():
        wanted[home / ZIP_FOLDER / f"{name}.zip"] = zipped(name, contents)
    return wanted


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content_of(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def recorded(path: Path) -> dict[str, str]:
    try:
        record = json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return {}
    if not isinstance(record, dict):
        return {}
    return {name: value for name, value in record.items() if isinstance(value, str)}


def replace_bytes(path: Path, data: bytes) -> None:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
    try:
        partial.write_bytes(data)
        if path.exists():
            partial.chmod(stat.S_IMODE(path.stat().st_mode))
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def outcome_for(
    current: bytes | None, wanted: bytes, written_before: str | None, force: bool
) -> str:
    if current is None:
        return WROTE
    if current == wanted:
        return UNCHANGED
    if digest(current) == written_before:
        return UPDATED
    return REPLACED if force else KEPT


def install(
    wanted: Mapping[Path, bytes], record_path: Path, force: bool
) -> Iterator[tuple[Path, str]]:
    record = recorded(record_path)
    record_before = content_of(record_path)
    outcomes = {
        path: outcome_for(content_of(path), content, record.get(str(path)), force)
        for path, content in wanted.items()
    }
    for path, content in wanted.items():
        if outcomes[path] in WRITES:
            replace_bytes(path, content)
        if outcomes[path] != KEPT:
            record[str(path)] = digest(content)
        yield path, outcomes[path]
    record_now = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode()
    if record_now == record_before:
        yield record_path, UNCHANGED
    else:
        replace_bytes(record_path, record_now)
        yield record_path, WROTE if record_before is None else UPDATED


def say(line: str) -> None:
    print(line, flush=True)


def run(options: argparse.Namespace) -> int:
    home = Path.home()
    claude_code = has_claude_code(home)
    kept = 0
    try:
        wanted = wanted_files(home, options.project, claude_code)
        for path, outcome in install(wanted, home / RECORD, options.force):
            say(f"{outcome} {path}")
            kept += outcome == KEPT
    except OSError as error:
        print(f"bcloud skills: {error}", file=sys.stderr)
        return 1
    if not claude_code:
        say(f"Skipped Claude Code: no claude on PATH and no folder {home / '.claude'}")
    if not options.project:
        say(
            "Cursor reads rules from a project folder only. For the fast-preview "
            "rule in a project: bcloud skills --project FOLDER"
        )
    if has_claude_desktop(home, sys.platform):
        say(
            "Claude Desktop reads no folder. Upload the zip files in "
            f"{home / ZIP_FOLDER} under Customize, Skills."
        )
    else:
        say(NO_CLAUDE_DESKTOP.format(folder=home / ZIP_FOLDER))
    if kept:
        files_kept = "1 file was" if kept == 1 else f"{kept} files were"
        print(
            f"bcloud skills: {files_kept} kept, because bcloud did not write what "
            "is in there now. --force replaces what was kept.",
            file=sys.stderr,
        )
        return 1
    return 0


def folder(value: str) -> Path:
    path = Path(value).expanduser().absolute()
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"there is no folder at {path}")
    return path


def add_command(commands: Any) -> None:
    command = commands.add_parser(
        "skills",
        help="install the fast-preview rule and the skills for the AI clients",
        description=(
            "Put the fast-preview rule and the skills where Cursor and Claude Code "
            "on this machine read them, and write the skills as zip files for the "
            "upload in Claude Desktop. A file that was changed after bcloud wrote "
            "it is kept."
        ),
    )
    command.add_argument(
        "--project",
        type=folder,
        action="append",
        default=[],
        metavar="FOLDER",
        help=(
            "also install the fast-preview rule as a Cursor rule of this project "
            "folder; can be given more than once"
        ),
    )
    command.add_argument(
        "--force",
        action="store_true",
        help="replace files although bcloud did not write what is in them now",
    )
    command.set_defaults(run=run)
