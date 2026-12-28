import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pytest
from tests.test_cli import SNAPSHOT_ID, keys, store_snapshot, wait_until
from tests.test_modal_backend import (
    DEPLOYING,
    PINNED_BLENDER_VERSION,
    FunctionStandIn,
    ModalStandIn,
)

from berd import blender_fetch, operations, scene_render
from berd.backends.job_process import closed_key
from berd.backends.local import BLENDER_VARIABLE, FFMPEG_VARIABLE
from berd.backends.modal_app import APP_NAME
from berd.cli import main
from berd.core.job import (
    JobSpec,
    JobState,
    cancel_key,
    error_key,
    frame_key,
    spec_key,
    video_key,
)
from berd.core.local_storage import LocalFolderStorage
from berd.core.snapshot import read_manifest
from berd.core.storage import Storage
from berd.core.storage_setting import STORAGE_VARIABLE

SAVED = re.compile(
    r"Saved snapshot (\w{12}) of (\S+): frames 1 to 250 at 96 by 54, "
    r"rendered with Cycles\."
)
RENDERS_HERE = re.compile(
    r"Job (\w{12}) renders frames 1 to 2 at 96 by 54 on this machine\."
)
RENDERING = {
    "job_id": "5c07d2e9a1b4",
    "state": "rendering",
    "frames_done": 0,
    "frames_total": 48,
    "seconds_running": 3,
    "seconds_left": None,
    "estimated_cost": None,
    "waiting_for_a_worker": None,
    "workers": None,
}

Berd = Callable[..., tuple[int, str, list[str]]]


@pytest.fixture
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Storage:
    root = tmp_path / "storage"
    monkeypatch.setenv(STORAGE_VARIABLE, str(root))
    return LocalFolderStorage(root)


@pytest.fixture
def berd(capsys: pytest.CaptureFixture[str]) -> Berd:
    def run(*arguments: object) -> tuple[int, str, list[str]]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err.splitlines()

    return run


class RendersAtOnce(FunctionStandIn):
    def spawn(self, storage: Storage, job_id: str, *settings: object) -> Any:
        call = super().spawn(storage, job_id, *settings)
        for frame in JobSpec.from_json(storage.get(spec_key(job_id))).frames:
            storage.put(frame_key(job_id, frame), b"a frame")
        storage.put(video_key(job_id), b"the video")
        return call


class FailsAtOnce(FunctionStandIn):
    def spawn(self, storage: Storage, job_id: str, *settings: object) -> Any:
        call = super().spawn(storage, job_id, *settings)
        storage.put(frame_key(job_id, 1), b"a frame")
        storage.put(error_key(job_id), b"Blender ran out of memory.")
        return call


class ModalThatRenders(ModalStandIn):
    job_process: type[FunctionStandIn] = RendersAtOnce

    def function(self, app: str, name: str) -> FunctionStandIn:
        return self.job_process(self, app, name)


@pytest.fixture
def on_modal() -> Iterator[ModalThatRenders]:
    on_modal = ModalThatRenders()
    yield on_modal
    on_modal.answers_after_all.set()


def saved_without_blender(storage: Storage, **settings: object) -> dict[str, Any]:
    store_snapshot(storage, PINNED_BLENDER_VERSION)
    return operations.summary(read_manifest(storage, SNAPSHOT_ID))


@pytest.fixture
def snapshot_without_blender(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operations, "snapshot", saved_without_blender)
    monkeypatch.setattr(blender_fetch, "blender_to_fetch", lambda: None)


def test_render_takes_a_scene_file_to_a_playable_video_in_one_command(
    scene_file: Path,
    blender: Path,
    ffmpeg: Path,
    storage: Storage,
    berd: Berd,
    probe_video: Callable[[Path], dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
    monkeypatch.setenv(FFMPEG_VARIABLE, str(ffmpeg))

    exit_status, out, said = berd("render", scene_file, "--frames", "1-2")

    saved, renders = SAVED.fullmatch(said[0]), RENDERS_HERE.fullmatch(said[1])
    assert exit_status == 0
    assert saved and renders
    snapshot_id, job_id = saved[1], renders[1]
    wait_until(lambda: closed_key(job_id) in keys(storage, job_id), "the job has ended")
    assert saved[2] == str(scene_file)
    assert read_manifest(storage, snapshot_id).source == str(scene_file)
    assert said[-1].startswith(f"Job {job_id} is done: 2 frames in ")
    assert said[-1].endswith(
        f"`berd fetch {job_id}` brings the frames and the video into a folder, "
        f"and `berd video {job_id}` prints a link to the video again."
    )
    for line in said[2:-1]:
        assert re.fullmatch(r"\d of 2 frames(, .+)?", line), line
    played = Path(unquote(urlparse(out.strip()).path))
    assert out == f"{played.as_uri()}\n"
    assert played == tmp_path / "storage" / video_key(job_id)
    assert probe_video(played)["nb_read_frames"] == "2"


def test_render_on_modal_deploys_the_app_and_names_the_workers_the_card_and_the_limit(
    snapshot_without_blender: None,
    storage: Storage,
    on_modal: ModalThatRenders,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    said: list[str] = []
    backend = on_modal.backend(storage, gpu="RTX-PRO-6000", max_workers=4)

    link = scene_render.video_of_a_scene_file(
        storage, backend, tmp_path / "launch.blend", said.append, frames="2"
    )

    [job_id] = on_modal.register
    assert on_modal.deploys == [APP_NAME]
    assert capsys.readouterr() == ("", DEPLOYING)
    assert said == [
        f"Saved snapshot {SNAPSHOT_ID} of None: frames 1 to 2 at 16 by 16, "
        "rendered with Cycles.",
        f"Job {job_id} renders frames 2 to 2 at 16 by 16 on Modal, on up to 4 "
        "workers with a GPU, RTX-PRO-6000. It is stopped before it costs more "
        "than $1.00.",
        said[-1],
    ]
    assert said[-1].startswith(f"Job {job_id} is done: 1 frame in ")
    assert link == (tmp_path / "storage" / video_key(job_id)).as_uri()


def test_render_of_a_job_that_fails_exits_1_with_what_the_job_said_and_prints_no_link(
    snapshot_without_blender: None,
    storage: Storage,
    on_modal: ModalThatRenders,
    berd: Berd,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_modal.job_process = FailsAtOnce
    monkeypatch.setattr(
        "berd.cli.backend_for", lambda storage, *settings: on_modal.backend(storage)
    )

    exit_status, out, said = berd("render", tmp_path / "launch.blend")

    [job_id] = on_modal.register
    assert (exit_status, out) == (1, "")
    assert said[-1] == (
        f"berd render: Job {job_id} has no video: it failed after 1 of 2 frames. "
        "Blender ran out of memory."
    )
    assert "without a GPU" in said[-2]


def test_ctrl_c_while_the_job_renders_cancels_the_job_and_ends_the_command(
    snapshot_without_blender: None,
    storage: Storage,
    on_modal: ModalThatRenders,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[str] = []
    on_modal.job_process = FunctionStandIn

    def ctrl_c(*_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(operations, "status", ctrl_c)

    with pytest.raises(KeyboardInterrupt):
        scene_render.video_of_a_scene_file(
            storage, on_modal.backend(storage), tmp_path / "launch.blend", said.append
        )

    [job_id] = on_modal.register
    assert said[2:] == [
        f"Stopping job {job_id}, because Ctrl-C ended the command.",
        f"Job {job_id} is cancelled.",
    ]
    assert cancel_key(job_id) in keys(storage, job_id)
    assert len(on_modal.cancelled) == 1


def test_how_far_a_job_is_gets_said_once_for_each_change(
    storage: Storage, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = {"chunks": 2, "seconds": 25}
    none_renders, one_renders = (
        {"rendering": rendering, "asked": 2} for rendering in (0, 1)
    )
    found = [
        RENDERING | {"waiting_for_a_worker": waiting, "workers": none_renders},
        RENDERING | {"waiting_for_a_worker": waiting, "workers": none_renders},
        RENDERING | {"waiting_for_a_worker": waiting, "workers": one_renders},
        RENDERING | {"frames_done": 12, "seconds_left": 95},
        RENDERING | {"frames_done": 12, "seconds_left": 95},
        RENDERING | {"frames_done": 30, "seconds_left": 40, "estimated_cost": 0.0712},
        RENDERING | {"frames_done": 48, "state": JobState.STITCHING.value},
        RENDERING | {"frames_done": 48, "state": JobState.DONE.value},
    ]
    asked: list[tuple[str, int]] = []
    said: list[str] = []

    def status(storage: Storage, job_id: str, wait_seconds: int) -> dict[str, Any]:
        asked.append((job_id, wait_seconds))
        return found[len(asked) - 1]

    monkeypatch.setattr(operations, "status", status)

    ended = scene_render.waited_for(storage, "5c07d2e9a1b4", said.append)

    assert ended == found[-1]
    assert asked == [("5c07d2e9a1b4", 5)] * len(found)
    assert said == [
        "0 of 48 frames, waiting for a worker for 25 s",
        "0 of 48 frames",
        "12 of 48 frames, about 1 min 35 s left",
        "30 of 48 frames, about 40 s left, about $0.07 for the whole job",
        "48 of 48 frames, making the video",
    ]


@pytest.mark.parametrize(
    ("ended", "told"),
    [
        ({"seconds_running": 61}, "48 frames in 1 min 1 s."),
        ({"seconds_running": None}, "48 frames."),
        (
            {"seconds_running": 48, "estimated_cost": 0.0669},
            "48 frames in 48 s, estimated at $0.07.",
        ),
        ({"frames_total": 1, "seconds_running": 120}, "1 frame in 2 min 0 s."),
    ],
)
def test_last_line_of_a_render_says_the_frames_the_time_and_the_estimated_cost(
    ended: dict[str, Any], told: str
) -> None:
    line = scene_render.said_at_the_end(RENDERING | ended)

    assert line.startswith(f"Job 5c07d2e9a1b4 is done: {told} `berd fetch ")


def test_scene_that_is_not_ready_is_not_rendered_unless_it_is_forced(
    project_template: Path,
    blender: Path,
    storage: Storage,
    berd: Berd,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(BLENDER_VARIABLE, str(blender))
    project = shutil.copytree(project_template, tmp_path / "film")
    missing = project / "textures" / "wood.png"
    missing.unlink()

    refused = berd("render", project / "shots" / "launch.blend")

    assert refused == (
        1,
        "",
        [
            "berd render: The scene is not ready to render on a worker.",
            f"error: Files the scene uses are missing: {missing}.",
            "Fix the scene, or render it as it is with --force.",
        ],
    )
    assert list(storage.list()) == []


def test_finding_of_a_scene_that_is_rendered_by_force_is_said_after_its_snapshot(
    storage: Storage,
) -> None:
    store_snapshot(storage, PINNED_BLENDER_VERSION)
    saved = operations.summary(read_manifest(storage, SNAPSHOT_ID)) | {
        "source": "/film/launch.blend",
        "engine": "BLENDER_EEVEE",
        "findings": [{"severity": "error", "check": "missing_file", "message": "A."}],
    }

    assert scene_render.said_of_the_snapshot(saved) == [
        f"Saved snapshot {SNAPSHOT_ID} of /film/launch.blend: frames 1 to 2 at 16 "
        "by 16, rendered with EEVEE.",
        "error: A.",
    ]


def options_in_the_help_of(command: str, capsys: pytest.CaptureFixture[str]) -> dict:
    with pytest.raises(SystemExit):
        main([command, "--help"])
    listed = capsys.readouterr().out.split("\noptions:\n")[1]
    entries = re.split(r"\n  (?=-)", f"\n{listed}")[1:]
    return {entry.split()[0]: " ".join(entry.split()) for entry in entries}


def test_render_takes_every_option_of_a_job_that_submit_takes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    of_submit = options_in_the_help_of("submit", capsys)
    of_render = options_in_the_help_of("render", capsys)

    assert len(of_submit) == 12
    assert of_render == of_submit | {"--force": of_render["--force"]}
    assert of_render["--force"] == (
        "--force render the scene although it is not ready to render"
    )


def test_help_of_render_says_what_it_prints_and_what_ctrl_c_does(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["render", "--help"])

    said = " ".join(capsys.readouterr().out.split())
    assert exit_.value.code == 0
    assert said.startswith("usage: berd render [-h] [--storage STORAGE] [--force]")
    assert "the last line, which is the link, goes to stdout" in said
    assert "Ctrl-C while the job renders stops the job." in said
    assert "The storage decides where the job renders" in said


def test_render_refuses_what_is_no_card_after_gpu_and_says_where_the_scene_file_goes(
    storage: Storage, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["render", "--gpu", "launch.blend"])

    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert "argument --gpu: 'launch.blend' is not a card a job on Modal is given" in (
        error
    )
    assert error.endswith("The scene file goes before --gpu.\n")
    assert list(storage.list()) == []
