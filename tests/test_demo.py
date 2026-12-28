import struct
import sys
import zlib
from collections.abc import Callable
from pathlib import Path

import pytest

from berd import blender_executable, demo, sample
from berd.backends.base import job_status
from berd.backends.local import BLENDER_VARIABLE
from berd.cli import main
from berd.core.blender_lock import pinned_version
from berd.core.job import JobState, video_key
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import read_manifest
from berd.core.storage_setting import STORAGE_VARIABLE

SAMPLE = sample.manifest()
THE_SAMPLE = (
    f"Snapshot {SAMPLE.snapshot_id} is the sample scene of berd, Fold: frames 1 to "
    "48 at 640 by 800, rendered with Cycles."
)


def png_chunk(kind: bytes, body: bytes) -> bytes:
    checksum = zlib.crc32(kind + body)
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", checksum)


def gray_png(width: int, height: int) -> bytes:
    row = b"\x00" + b"\x80\x80\x80" * width
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(row * height))
        + png_chunk(b"IEND", b"")
    )


BLENDER_THAT_RENDERS_AND_ENCODES_AT_ONCE = f"""#!{sys.executable}
import json
import sys
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("Blender VERSION LTS")
    sys.exit()
script = Path(sys.argv[sys.argv.index("--python") + 1]).name
arguments = sys.argv[sys.argv.index("--") + 1 :]
if script == "render_frames.py":
    _, _, output, *frames = arguments
    Path(output).mkdir()
    for frame in frames:
        image = Path(output) / f"{{frame}}.png"
        image.write_bytes(bytes.fromhex("{gray_png(16, 20).hex()}"))
        report = {{"frame": int(frame), "path": str(image), "scene_device": "CPU"}}
        print("berd-frame " + json.dumps(report), flush=True)
elif script == "encode_video.py":
    directory, pattern, first, last, _, _, video = arguments
    there = [
        frame
        for frame in range(int(first), int(last) + 1)
        if (Path(directory) / (pattern % frame)).is_file()
    ]
    Path(video).write_bytes(b"the video of the sample")
    Path(video).with_name("encoded").write_text(json.dumps({{"frames": len(there)}}))
else:
    sys.exit(f"This Blender was started for {{script}}.")
"""
BLENDER_THAT_RENDERS_NOTHING = f"""#!{sys.executable}
import sys

if sys.argv[1:] == ["--version"]:
    print("Blender VERSION LTS")
    sys.exit()
sys.exit("Blender has no room on its disk.")
"""


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "storage"
    monkeypatch.setenv(STORAGE_VARIABLE, str(folder))
    return folder


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Path]:
    def write(script: str, version: str = pinned_version()) -> Path:
        blender = tmp_path / "stand-in-blender"
        blender.write_text(script.replace("VERSION", version))
        blender.chmod(0o755)
        monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
        return blender

    return write


@pytest.fixture
def no_tool_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "no-tools"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))


@pytest.mark.usefixtures("no_tool_on_path")
def test_demo_renders_the_sample_on_this_machine_and_prints_the_link_to_its_video(
    folder: Path, stand_in: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    stand_in(BLENDER_THAT_RENDERS_AND_ENCODES_AT_ONCE)

    assert main(["demo"]) == 0

    printed = capsys.readouterr()
    storage = LocalFolderStorage(folder)
    [job_id] = {kept.key.split("/")[1] for kept in storage.list("jobs/")}
    video = folder / video_key(job_id)
    assert video.read_bytes() == b"the video of the sample"
    assert printed.out == f"{video.as_uri()}\n"
    told = printed.err.splitlines()
    assert told[:2] == [
        THE_SAMPLE,
        f"Job {job_id} renders frames 1 to 48 at 640 by 800 on this machine.",
    ]
    assert told[-1].startswith(f"Job {job_id} is done: 48 frames")
    assert job_status(storage, job_id).state is JobState.DONE
    assert read_manifest(storage, SAMPLE.snapshot_id) == SAMPLE


def test_demo_renders_on_this_machine_where_the_storage_setting_names_a_modal_volume(
    tmp_path: Path,
    stand_in: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stand_in(BLENDER_THAT_RENDERS_AND_ENCODES_AT_ONCE)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://renders")

    assert main(["demo"]) == 0

    storage = LocalFolderStorage(tmp_path / "home" / "berd")
    [job_id] = {kept.key.split("/")[1] for kept in storage.list("jobs/")}
    assert capsys.readouterr().out == f"{(storage.root / video_key(job_id)).as_uri()}\n"


def test_sample_that_does_not_render_ends_the_demo_with_what_the_job_said(
    folder: Path, stand_in: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    stand_in(BLENDER_THAT_RENDERS_NOTHING)

    assert main(["demo"]) == 1

    printed = capsys.readouterr()
    [job_id] = {
        kept.key.split("/")[1] for kept in LocalFolderStorage(folder).list("jobs/")
    }
    assert printed.out == ""
    error = [line for line in printed.err.splitlines() if line.startswith("berd demo")]
    assert error == [
        f"berd demo: Job {job_id} has no video: it failed after 0 of 48 frames. "
        "Rendering frames 1 to 8 failed, attempt 3 of 3: Blender exited with "
        "status 1:"
    ]
    assert printed.err.splitlines()[-1] == "Blender has no room on its disk."


def test_demo_with_a_named_blender_of_another_version_is_refused_and_starts_no_job(
    folder: Path, stand_in: Callable[..., Path], capsys: pytest.CaptureFixture[str]
) -> None:
    blender = stand_in(BLENDER_THAT_RENDERS_NOTHING, version="4.2.1")

    assert main(["demo"]) == 1

    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines() == [
        THE_SAMPLE,
        f"berd demo: {blender} is Blender 4.2.1, and the snapshot was saved with "
        f"Blender {SAMPLE.blender_version}. A snapshot renders with the version "
        f"that saved it. Set {BLENDER_VARIABLE} to a Blender {SAMPLE.blender_version}.",
    ]
    assert LocalFolderStorage(folder).list("jobs/") == []


def test_blender_that_is_named_or_installed_renders_the_sample_and_nothing_is_fetched(
    installed_stand_in: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data_home, installed = installed_stand_in
    monkeypatch.setattr(demo, "install", pytest.fail)
    monkeypatch.setenv(blender_executable.DATA_HOME_VARIABLE, str(data_home))
    told: list[str] = []

    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    assert demo.blender_for_the_sample(told.append) == installed
    monkeypatch.setenv(BLENDER_VARIABLE, "/opt/blender/blender")
    assert demo.blender_for_the_sample(told.append) == "/opt/blender/blender"

    assert told == []


def test_machine_without_the_pinned_blender_fetches_it_first_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = blender_executable.pinned_build()
    fetched = tmp_path / "fetched" / "blender"
    done: list[tuple[object, ...]] = []

    def install(build: object, root: Path) -> blender_executable.Installed:
        done.append(("install", build, root))
        return blender_executable.Installed(fetched, source="https://a.mirror/")

    def check_it_starts(blender: Path, version: str) -> None:
        done.append(("check", blender, version))

    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    monkeypatch.setenv(blender_executable.DATA_HOME_VARIABLE, str(tmp_path / "data"))
    monkeypatch.setattr(demo, "install", install)
    monkeypatch.setattr(demo, "check_it_starts", check_it_starts)
    told: list[str] = []

    assert demo.blender_for_the_sample(told.append) == fetched

    megabytes = build.size // blender_executable.MEGABYTE
    assert told == [
        f"This machine has no Blender {build.version} yet. It is fetched once, "
        f"{megabytes} MB."
    ]
    assert done == [
        ("install", build, tmp_path / "data" / "berd" / "blender"),
        ("check", fetched, build.version),
    ]


def test_blender_that_cannot_be_fetched_ends_the_demo_with_the_reason(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def install(build: object, root: Path) -> None:
        raise blender_executable.InstallError("No source delivered the archive.")

    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    monkeypatch.setenv(blender_executable.DATA_HOME_VARIABLE, str(folder / "data"))
    monkeypatch.setattr(demo, "install", install)

    assert main(["demo"]) == 1

    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines()[-1] == "berd demo: No source delivered the archive."
    assert not (folder / "jobs").exists()
