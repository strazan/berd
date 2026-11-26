import io
import json
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from blendercloud.backends.local import open_key
from blendercloud.cli import main
from blendercloud.core.job import (
    JobSpec,
    cancel_key,
    frame_key,
    job_prefix,
    spec_key,
    video_key,
)
from blendercloud.core.live_blender import PORT_VARIABLE
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.snapshot import (
    Manifest,
    PackedFile,
    manifest_key,
    scene_key,
)
from blendercloud.core.storage import Storage
from blendercloud.operations import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    STORAGE_VARIABLE,
)

JOB_ID = "5c07d2e9a1b4"
SNAPSHOT_ID = "3f9a1c0b77e2"
SPEC = JobSpec(
    snapshot_id=SNAPSHOT_ID,
    blender_version="5.2.5",
    frame_start=3,
    frame_end=10,
    frame_rate=24,
)
RENDER_VERBS = ["snapshot", "submit", "status", "preview", "video", "cancel"]

Bcloud = Callable[..., tuple[int, str, str]]


def frame_image(size: tuple[int, int] = (16, 16)) -> bytes:
    data = io.BytesIO()
    Image.new("RGB", size, (128, 128, 128)).save(data, format="PNG")
    return data.getvalue()


def store_snapshot(storage: Storage, blender_version: str) -> None:
    manifest = Manifest(
        snapshot_id=SNAPSHOT_ID,
        created_at="2026-11-25T23:10:00+00:00",
        blender_version=blender_version,
        source=None,
        scene="Scene",
        engine="CYCLES",
        frame_start=1,
        frame_end=2,
        frame_step=1,
        frame_rate=24,
        resolution=(16, 16),
        size=5,
        sha256="ab" * 32,
        files=(PackedFile(path="scene.blend", size=5, sha256="cd" * 32),),
        findings=(),
    )
    storage.put(scene_key(SNAPSHOT_ID), b"scene")
    storage.put(manifest_key(SNAPSHOT_ID), manifest.to_json().encode())


def store_job(storage: Storage, frames: tuple[int, ...] = ()) -> None:
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    for frame in frames:
        storage.put(frame_key(JOB_ID, frame), frame_image())


def keys(storage: Storage, job_id: str) -> list[str]:
    return [stored.key for stored in storage.list(job_prefix(job_id))]


@pytest.fixture
def storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "storage"
    monkeypatch.setenv(STORAGE_VARIABLE, str(root))
    return root


@pytest.fixture
def storage(storage_root: Path) -> Storage:
    return LocalFolderStorage(storage_root)


@pytest.fixture
def bcloud(capsys: pytest.CaptureFixture[str]) -> Bcloud:
    def run(*arguments: object) -> tuple[int, str, str]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


def test_bcloud_without_a_command_exits_with_its_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main([])

    assert exit_.value.code == 2
    assert "usage: bcloud" in capsys.readouterr().err


def test_help_names_the_mcp_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["--help"])

    assert exit_.value.code == 0
    assert "MCP server on stdio" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize(
    "option", [["--transport", "http"], ["--host", "0.0.0.0"], ["--port", "8000"]]
)
def test_mcp_command_has_no_option_to_serve_over_the_network(
    capsys: pytest.CaptureFixture[str], option: list[str]
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["mcp", *option])

    assert exit_.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_help_names_the_render_verbs(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])

    commands = [
        line.split()[0]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("    ") and line[4] != " "
    ]
    assert commands == ["mcp", "connect", *RENDER_VERBS]


def test_snapshot_without_a_blender_to_talk_to_exits_1_and_says_how_to_start_one(
    storage: Storage,
    bcloud: Bcloud,
    unused_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))

    exit_status, out, error = bcloud("snapshot")

    assert (exit_status, out) == (1, "")
    assert error.startswith(
        f"bcloud snapshot: No Blender is listening on 127.0.0.1:{unused_port}."
    )
    assert list(storage.list()) == []


def test_status_reads_the_job_from_the_storage_folder_of_the_variable(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3, 4))

    exit_status, out, error = bcloud("status", JOB_ID)

    assert (exit_status, error) == (0, "")
    assert json.loads(out) == {
        "job_id": JOB_ID,
        "state": "rendering",
        "frames_done": 2,
        "frames_total": 8,
        "last_error": None,
    }


def test_storage_option_names_another_folder_than_the_variable(
    storage: Storage, bcloud: Bcloud, tmp_path: Path
) -> None:
    store_job(LocalFolderStorage(tmp_path / "elsewhere"), frames=(3,))

    exit_status, out, _ = bcloud("status", JOB_ID, "--storage", tmp_path / "elsewhere")

    assert exit_status == 0
    assert json.loads(out)["frames_done"] == 1
    assert bcloud("status", JOB_ID)[0] == 1


def test_storage_is_a_folder_in_the_home_directory_when_nothing_names_one(
    bcloud: Bcloud, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    store_job(LocalFolderStorage(tmp_path / "blendercloud"))

    assert bcloud("status", JOB_ID)[0] == 0


@pytest.mark.parametrize("verb", ["status", "preview", "video", "cancel"])
def test_verb_for_a_job_that_is_not_in_storage_exits_1_and_says_so(
    storage: Storage, bcloud: Bcloud, verb: str
) -> None:
    assert bcloud(verb, JOB_ID) == (
        1,
        "",
        f"bcloud {verb}: There is no job {JOB_ID}.\n",
    )


@pytest.mark.parametrize(
    ("tools", "message"),
    [
        (["--blender", "MISSING"], "Blender was not found as 'MISSING'. "),
        (["--ffmpeg", "MISSING"], "ffmpeg was not found as 'MISSING'. "),
    ],
)
def test_submit_without_blender_or_ffmpeg_exits_1_and_starts_no_job(
    storage: Storage,
    bcloud: Bcloud,
    blender: Path,
    blender_version: str,
    ffmpeg: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tools: list[str],
    message: str,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
    monkeypatch.setenv(FFMPEG_VARIABLE, str(ffmpeg))
    missing = str(tmp_path / "missing")
    store_snapshot(storage, blender_version)

    exit_status, out, error = bcloud(
        "submit", SNAPSHOT_ID, *(tool.replace("MISSING", missing) for tool in tools)
    )

    assert (exit_status, out) == (1, "")
    assert error.startswith("bcloud submit: " + message.replace("MISSING", missing))
    assert storage.list("jobs/") == []


def test_submit_of_a_snapshot_that_is_not_in_storage_exits_1(
    storage: Storage, bcloud: Bcloud
) -> None:
    assert bcloud("submit", SNAPSHOT_ID) == (
        1,
        "",
        f"bcloud submit: There is no snapshot {SNAPSHOT_ID}. "
        "Save a snapshot of the scene first.\n",
    )


def test_preview_is_written_to_the_temporary_directory_unless_a_file_is_named(
    storage: Storage,
    bcloud: Bcloud,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporary"))
    (tmp_path / "temporary").mkdir()
    store_job(storage, frames=(3, 4))
    storage.put(frame_key(JOB_ID, 7), frame_image((2048, 1024)))

    _, by_default, _ = bcloud("preview", JOB_ID)
    _, named, _ = bcloud(
        "preview", JOB_ID, "--frame", 7, "--size", 512, "--output", tmp_path / "small"
    )

    default_image = (
        tmp_path / "temporary" / "blendercloud-previews" / f"{JOB_ID}_frame_0007.jpg"
    )
    assert json.loads(by_default) == {
        "job_id": JOB_ID,
        "frame": 7,
        "image": str(default_image),
        "width": 1024,
        "height": 512,
    }
    assert json.loads(named) == {
        "job_id": JOB_ID,
        "frame": 7,
        "image": str(tmp_path / "small"),
        "width": 512,
        "height": 256,
    }
    for image, size in ((default_image, (1024, 512)), (tmp_path / "small", (512, 256))):
        with Image.open(image) as written:
            assert (written.format, written.size) == ("JPEG", size)


def test_video_prints_a_link_that_lasts_as_long_as_asked(
    storage: Storage, storage_root: Path, bcloud: Bcloud
) -> None:
    store_job(storage)
    storage.put(video_key(JOB_ID), b"the video")

    exit_status, out, _ = bcloud("video", JOB_ID, "--expires-in", 5)

    video = json.loads(out)
    lifetime = datetime.fromisoformat(video["expires_at"]) - datetime.now(UTC)
    assert exit_status == 0
    assert video["link"] == (storage_root / video_key(JOB_ID)).as_uri()
    assert (video["size"], video["duration"]) == (9, 0.333)
    assert timedelta(minutes=4) < lifetime <= timedelta(minutes=5)


def test_video_of_a_job_that_is_still_rendering_exits_1_and_says_how_far_it_is(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3, 4))

    assert bcloud("video", JOB_ID) == (
        1,
        "",
        f"bcloud video: Job {JOB_ID} has no video: "
        "it is rendering, 2 of 8 frames are done.\n",
    )


def test_cancel_marks_the_job_as_cancelled_and_prints_its_state(
    storage: Storage, bcloud: Bcloud
) -> None:
    store_job(storage, frames=(3,))
    storage.put(open_key(JOB_ID), b"")

    exit_status, out, _ = bcloud("cancel", JOB_ID)

    assert exit_status == 0
    assert json.loads(out) == {
        "job_id": JOB_ID,
        "state": "cancelled",
        "frames_done": 1,
        "frames_total": 8,
        "last_error": None,
    }
    assert cancel_key(JOB_ID) in keys(storage, JOB_ID)


@pytest.mark.parametrize(
    "arguments",
    [
        ["submit"],
        ["status"],
        ["cancel"],
        ["snapshot", SNAPSHOT_ID],
        ["preview", JOB_ID, "--frame", "first"],
        ["preview", JOB_ID, "--size", "511"],
        ["preview", JOB_ID, "--size", "1025"],
        ["preview", JOB_ID, "--size", "large"],
        ["video", JOB_ID, "--expires-in", "0"],
        ["video", JOB_ID, "--expires-in", "soon"],
    ],
)
def test_command_line_that_is_not_understood_exits_2(
    storage: Storage, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(arguments)

    assert stopped.value.code == 2
    assert "usage: bcloud" in capsys.readouterr().err
    assert list(storage.list()) == []
