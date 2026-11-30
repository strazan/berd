import hashlib
import json
import os
import secrets
import subprocess
import tarfile
import tempfile
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from functools import partial
from importlib.resources import files
from importlib.util import find_spec
from operator import attrgetter, itemgetter
from pathlib import Path
from typing import Any, BinaryIO, Literal, Protocol, Self

import zstandard

from berd import blender_scripts
from berd.core.live_blender import LiveBlender
from berd.core.storage import Storage
from berd.core.time_limit import within

Severity = Literal["error", "warning"]
CopiesTheScene = Callable[[Path], dict[str, Any]]

SCENE_NAME = "scene.blend"
FILES_NAME = "files.tar.zst"
SNAPSHOTS_FOLDER = "snapshots"
MANIFEST_NAME = "manifest.json"
BUILT_IN_ENGINES = frozenset({"BLENDER_EEVEE", "BLENDER_WORKBENCH", "CYCLES"})
FRAME_RATE_BASE_DIGITS = 6
MAX_LISTED = 10
LOG_TAIL_LINES = 20
REMOVE_SECONDS = 60.0
SAVE_COPY = files(blender_scripts).joinpath("save_copy.py")
PACK_SCRIPT = Path(blender_scripts.__file__).with_name("pack_scene.py")
COPY_SCENE_FILE = Path(blender_scripts.__file__).with_name("copy_scene_file.py")
ERROR_OF_BLENDER = "Error: "


class SnapshotError(Exception):
    pass


@dataclass(frozen=True)
class Finding:
    severity: Severity
    check: str
    message: str


class PreflightError(SnapshotError):
    def __init__(self, findings: Sequence[Finding]) -> None:
        self.findings = tuple(findings)
        errors = [
            finding.message for finding in self.findings if finding.severity == "error"
        ]
        super().__init__(
            "The scene is not ready to render on a worker. " + " ".join(errors)
        )


@dataclass(frozen=True)
class PackedFile:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Manifest:
    snapshot_id: str
    created_at: str
    blender_version: str
    source: str | None
    scene: str
    engine: str
    frame_start: int
    frame_end: int
    frame_step: int
    frame_rate: float
    resolution: tuple[int, int]
    size: int
    sha256: str
    files: tuple[PackedFile, ...]
    findings: tuple[Finding, ...]

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str | bytes) -> Self:
        try:
            fields = json.loads(text)
            return cls(
                **{
                    **fields,
                    "resolution": tuple(fields["resolution"]),
                    "files": tuple(PackedFile(**file) for file in fields["files"]),
                    "findings": tuple(
                        Finding(**finding) for finding in fields["findings"]
                    ),
                }
            )
        except (ValueError, TypeError, KeyError) as error:
            raise SnapshotError(
                f"{MANIFEST_NAME} is not a snapshot manifest: {error!r}"
            ) from error


def new_snapshot_id() -> str:
    return secrets.token_hex(6)


def snapshot_prefix(snapshot_id: str) -> str:
    return f"{SNAPSHOTS_FOLDER}/{snapshot_id}/"


def scene_key(snapshot_id: str) -> str:
    return snapshot_prefix(snapshot_id) + SCENE_NAME


def files_key(snapshot_id: str) -> str:
    return snapshot_prefix(snapshot_id) + FILES_NAME


def manifest_key(snapshot_id: str) -> str:
    return snapshot_prefix(snapshot_id) + MANIFEST_NAME


class TakesFiles(Protocol):
    def put(self, key: str, data: bytes) -> None: ...

    def put_file(self, key: str, source: Path) -> None: ...

    def delete(self, key: str) -> None: ...


def remove_each(storage: TakesFiles, keys: Iterable[str]) -> None:
    for key in keys:
        with suppress(Exception):
            storage.delete(key)


def remove_what_is_there(storage: TakesFiles, keys: Sequence[str]) -> None:
    with suppress(Exception):
        within(REMOVE_SECONDS, lambda: remove_each(storage, keys))


class Written:
    def __init__(self, storage: TakesFiles) -> None:
        self.storage = storage
        self.keys: list[str] = []

    def put(self, key: str, data: bytes) -> None:
        self.keys.append(key)
        self.storage.put(key, data)

    def put_file(self, key: str, source: Path) -> None:
        self.keys.append(key)
        self.storage.put_file(key, source)


def save_snapshot(
    storage: TakesFiles,
    blender: LiveBlender | None = None,
    *,
    project: Path | None = None,
    force: bool = False,
) -> Manifest:
    blender = blender or LiveBlender.from_environment()
    copy_the_scene = partial(copy_of_the_open_scene, blender)
    return snapshot_of(storage, copy_the_scene, project, force)


def save_snapshot_of_file(
    storage: TakesFiles,
    scene: Path,
    blender: Path | str,
    *,
    project: Path | None = None,
    force: bool = False,
) -> Manifest:
    copy_the_scene = partial(copy_of_a_scene_file, blender, scene.absolute())
    return snapshot_of(storage, copy_the_scene, project, force)


def snapshot_of(
    storage: TakesFiles,
    copy_the_scene: CopiesTheScene,
    project: Path | None,
    force: bool,
) -> Manifest:
    written = Written(storage)
    try:
        return write_snapshot(written, copy_the_scene, project, force)
    except Exception:
        remove_what_is_there(storage, written.keys)
        raise


def copy_of_the_open_scene(blender: LiveBlender, scene_file: Path) -> dict[str, Any]:
    return blender.run(
        f"{SAVE_COPY.read_text()}\n\nresult = save_copy({str(scene_file)!r})\n"
    )


def copy_of_a_scene_file(
    blender: Path | str, scene: Path, scene_file: Path
) -> dict[str, Any]:
    if not scene.is_file():
        raise SnapshotError(
            f"{scene} is not a file on this machine, so there is no scene to save "
            "a snapshot of."
        )
    answer = scene_file.with_name("answer")
    run_in_the_background(
        blender,
        [
            "--python",
            str(COPY_SCENE_FILE),
            "--",
            str(scene),
            str(scene_file),
            str(answer),
        ],
        f"opening {scene}",
    )
    told = json.loads(answer.read_text())
    if "refused" in told:
        said = told["refused"].strip().removeprefix(ERROR_OF_BLENDER)
        raise SnapshotError(f"Blender did not open {scene}. It said: {said}")
    return told["scene"]


def write_snapshot(
    storage: Written,
    copy_the_scene: CopiesTheScene,
    project: Path | None,
    force: bool,
) -> Manifest:
    snapshot_id = new_snapshot_id()
    with tempfile.TemporaryDirectory(prefix="berd-snapshot-") as directory:
        scene_file = Path(directory) / SCENE_NAME
        scene = copy_the_scene(scene_file)
        report = pack_scene(scene["blender"], scene_file, Path(directory) / "report")
        findings = preflight(report, project and project.absolute())
        if not force and any(finding.severity == "error" for finding in findings):
            raise PreflightError(findings)
        with scene_file.open("rb") as file:
            packed = [
                PackedFile(
                    path=SCENE_NAME,
                    size=scene_file.stat().st_size,
                    sha256=hashlib.file_digest(file, "sha256").hexdigest(),
                )
            ]
        if report["files"]:
            archive = Path(directory) / FILES_NAME
            packed += archive_files(report["files"], archive)
            storage.put_file(files_key(snapshot_id), archive)
        storage.put_file(scene_key(snapshot_id), scene_file)
    manifest = Manifest(
        snapshot_id=snapshot_id,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        blender_version=scene["blender_version"],
        source=scene["source"] or None,
        scene=scene["scene"],
        engine=report["engine"],
        frame_start=scene["frame_start"],
        frame_end=scene["frame_end"],
        frame_step=scene["frame_step"],
        frame_rate=frame_rate(scene["fps"], scene["fps_base"]),
        resolution=tuple(scene["resolution"]),
        size=sum(file.size for file in packed),
        sha256=content_hash(packed),
        files=tuple(packed),
        findings=tuple(findings),
    )
    storage.put(manifest_key(snapshot_id), manifest.to_json().encode())
    return manifest


def read_manifest(storage: Storage, snapshot_id: str) -> Manifest:
    return Manifest.from_json(storage.get(manifest_key(snapshot_id)))


def fetch_snapshot(storage: Storage, snapshot_id: str, directory: Path) -> Path:
    directory.mkdir()
    scene = directory / SCENE_NAME
    storage.get_file(scene_key(snapshot_id), scene)
    stored = [stored.key for stored in storage.list(snapshot_prefix(snapshot_id))]
    if files_key(snapshot_id) in stored:
        archive = directory / FILES_NAME
        storage.get_file(files_key(snapshot_id), archive)
        try:
            with (
                archive.open("rb") as compressed,
                zstandard.ZstdDecompressor().stream_reader(compressed) as plain,
                tarfile.open(fileobj=plain, mode="r|") as tar,
            ):
                tar.extractall(directory, filter="data")
        except (tarfile.TarError, zstandard.ZstdError) as error:
            raise SnapshotError(
                f"The files of snapshot {snapshot_id} cannot be unpacked: {error}"
            ) from error
        archive.unlink()
    return scene


def frame_rate(fps: int, fps_base: float) -> float:
    rate = fps / round(fps_base, FRAME_RATE_BASE_DIGITS)
    return int(rate) if rate.is_integer() else rate


def content_hash(packed: Iterable[PackedFile]) -> str:
    digest = hashlib.sha256()
    for file in sorted(packed, key=attrgetter("path")):
        digest.update(f"{file.sha256}  {file.path}\n".encode())
    return digest.hexdigest()


def pack_scene(blender: str, scene_file: Path, report_file: Path) -> dict[str, Any]:
    tracer = Path(find_spec("blender_asset_tracer").origin).parents[1]
    run_in_the_background(
        blender,
        [
            "--python-expr",
            f"import site; site.addsitedir({str(tracer)!r})",
            "--python",
            str(PACK_SCRIPT),
            "--",
            str(scene_file),
            str(report_file),
        ],
        "packing the scene",
    )
    return json.loads(report_file.read_text())


def run_in_the_background(
    blender: Path | str, arguments: Sequence[str], doing: str
) -> None:
    completed = subprocess.run(
        [
            str(blender),
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            *arguments,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        log = completed.stdout.strip().splitlines()[-LOG_TAIL_LINES:]
        raise SnapshotError(
            f"Blender exited with status {completed.returncode} "
            f"while {doing}:\n" + "\n".join(log)
        )


def preflight(report: dict[str, Any], project: Path | None) -> list[Finding]:
    engine = report["engine"]
    findings = []
    if report["missing"]:
        findings.append(
            Finding(
                "error",
                "missing_file",
                f"Files the scene uses are missing: {listed(report['missing'])}.",
            )
        )
    for sequence in report["sequences"]:
        findings.append(
            Finding(
                "error",
                "missing_file",
                f"Files of the image sequence {sequence['sequence']} that the "
                f"frames of the scene use are missing: {listed(sequence['missing'])}.",
            )
        )
    if report["simulations"]:
        findings.append(
            Finding(
                "error",
                "simulation",
                "Simulations need a bake that is stored in the scene file: "
                f"{listed(report['simulations'])}.",
            )
        )
    if engine not in BUILT_IN_ENGINES:
        findings.append(
            Finding(
                "error",
                "engine",
                f"The render engine {engine} comes from an add-on, "
                "which render workers do not have.",
            )
        )
    if report["scripts"]:
        findings.append(
            Finding(
                "warning",
                "scripts",
                "The scene runs Python, which render workers do not run: "
                f"{report['scripts']}.",
            )
        )
    outside = [
        file["origin"]
        for file in report["files"]
        if project and not Path(file["origin"]).is_relative_to(project)
    ]
    if outside:
        findings.append(
            Finding(
                "warning",
                "outside_project",
                f"The snapshot holds files from outside the project folder {project}: "
                f"{listed(outside)}.",
            )
        )
    return findings


def listed(items: Sequence[str]) -> str:
    shown = ", ".join(items[:MAX_LISTED])
    if len(items) > MAX_LISTED:
        return f"{shown} and {len(items) - MAX_LISTED} more"
    return shown


class HashedFile:
    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        self._digest = hashlib.sha256()

    def read(self, size: int) -> bytes:
        data = self._file.read(size)
        self._digest.update(data)
        return data

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


def archive_files(entries: Sequence[dict[str, str]], archive: Path) -> list[PackedFile]:
    packed = []
    with (
        archive.open("wb") as compressed,
        zstandard.ZstdCompressor(threads=-1).stream_writer(compressed) as plain,
        tarfile.open(fileobj=plain, mode="w|") as tar,
    ):
        for entry in sorted(entries, key=itemgetter("path")):
            with Path(entry["source"]).open("rb") as source:
                member = tarfile.TarInfo(entry["path"])
                member.size = os.fstat(source.fileno()).st_size
                hashed = HashedFile(source)
                tar.addfile(member, hashed)
            packed.append(
                PackedFile(
                    path=entry["path"], size=member.size, sha256=hashed.hexdigest()
                )
            )
    return packed
