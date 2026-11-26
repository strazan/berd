import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

import pytest

import fetch_blender
from blendercloud.core.live_blender import HELLO, LiveBlender
from blendercloud.core.wire_formats import OFFICIAL

BLENDER_OVERRIDE_VARIABLE = "BLENDERCLOUD_BLENDER"
BLENDER_TIMEOUT_SECONDS = 120
BLENDER_SCRIPTS = Path(__file__).resolve().parent / "blender_scripts"
XVFB_SCREEN = "-screen 0 1280x800x24"
HELLO_REQUEST = OFFICIAL.request(HELLO)
HELLO_ANSWER = b'{"status": "ok", "result": {}}\0'
SCENE_SIZE = (96, 54)
STARTUP_SCENE_SIZE = (640, 360)
SET_STARTUP_SCENE_SIZE = f"""
import bpy

render = bpy.context.scene.render
render.resolution_x, render.resolution_y = {STARTUP_SCENE_SIZE}
"""
BUILD_SCENE = """
import sys

import bpy

path, width, height = sys.argv[sys.argv.index("--") + 1 :]
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 4
scene.cycles.use_denoising = False
scene.render.resolution_x = int(width)
scene.render.resolution_y = int(height)
scene.render.resolution_percentage = 100
scene.render.image_settings.media_type = "VIDEO"
scene.render.use_stamp_frame = True
cube = bpy.data.objects["Cube"]
cube.location.x = -2
cube.keyframe_insert("location", frame=1)
cube.location.x = 2
cube.keyframe_insert("location", frame=4)
bpy.ops.wm.save_as_mainfile(filepath=path)
"""
VIDEO_STREAM_ENTRIES = (
    "stream=codec_name,pix_fmt,width,height,r_frame_rate,nb_read_frames,color_space"
)

AddonAnswering = Callable[
    [bytes | None], AbstractContextManager[tuple[int, list[bytes]]]
]
Service = Callable[[Callable[[socket.socket], None]], AbstractContextManager[int]]


def media_tool(name: str) -> Path:
    executable = shutil.which(name)
    if executable is None:
        pytest.fail(f"No {name} on PATH. Install ffmpeg to run the video tests.")
    return Path(executable)


@pytest.fixture(scope="session")
def blender_version() -> str:
    return fetch_blender.pinned_version()


@pytest.fixture(scope="session")
def blender() -> Path:
    override = os.environ.get(BLENDER_OVERRIDE_VARIABLE)
    executable = Path(override) if override else fetch_blender.pinned_build().executable
    if not executable.is_file():
        pytest.fail(
            f"No Blender at {executable}. Run `uv run python scripts/fetch_blender.py` "
            f"or point {BLENDER_OVERRIDE_VARIABLE} at a Blender executable."
        )
    return executable


@pytest.fixture(scope="session")
def scene_size() -> tuple[int, int]:
    return SCENE_SIZE


@pytest.fixture(scope="session")
def startup_scene_size() -> tuple[int, int]:
    return STARTUP_SCENE_SIZE


@pytest.fixture(scope="session")
def preview_size(startup_scene_size: tuple[int, int]) -> list[int]:
    width, height = startup_scene_size
    return [width // 2, height // 2]


@pytest.fixture(scope="session")
def scene_file(blender: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("scene") / "scene.blend"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python-expr",
            BUILD_SCENE,
            "--",
            path,
            *map(str, SCENE_SIZE),
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    return path


@pytest.fixture(scope="session")
def ffmpeg() -> Path:
    return media_tool("ffmpeg")


@pytest.fixture(scope="session")
def read_pixels(ffmpeg: Path) -> Callable[[Path], bytes]:
    def read(media: Path) -> bytes:
        return subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                media,
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout

    return read


@pytest.fixture(scope="session")
def probe_video() -> Callable[[Path], dict[str, Any]]:
    ffprobe = media_tool("ffprobe")

    def probe(video: Path) -> dict[str, Any]:
        completed = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-count_frames",
                "-select_streams",
                "v:0",
                "-show_entries",
                VIDEO_STREAM_ENTRIES,
                "-of",
                "json",
                video,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        (stream,) = json.loads(completed.stdout)["streams"]
        return stream

    return probe


def serve_blender(
    command: list[str | Path], folder: Path, addon: str = "mcp_addon.py"
) -> Iterator[LiveBlender]:
    port_file = folder / "port"
    log_file = folder / "blender.log"
    temporary = folder / "tmp"
    temporary.mkdir()
    with log_file.open("w") as log:
        process = subprocess.Popen(
            [
                *command,
                "--factory-startup",
                "--python-expr",
                SET_STARTUP_SCENE_SIZE,
                "--python",
                BLENDER_SCRIPTS / addon,
                "--",
                port_file,
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            env={**os.environ, "TMPDIR": str(temporary)},
            start_new_session=True,
        )
    try:
        deadline = time.monotonic() + BLENDER_TIMEOUT_SECONDS
        while not port_file.exists():
            if process.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"Blender opened no socket:\n{log_file.read_text()}")
            time.sleep(0.05)
        yield LiveBlender(port=int(port_file.read_text()))
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        process.wait()


@pytest.fixture(scope="session")
def live_blender(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveBlender]:
    folder = tmp_path_factory.mktemp("live-blender")
    yield from serve_blender([blender, "--background"], folder)


@pytest.fixture(scope="session")
def community_blender(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveBlender]:
    folder = tmp_path_factory.mktemp("community-blender")
    command = [blender, "--background"]
    yield from serve_blender(command, folder, addon="community_addon.py")


def on_a_display(blender: Path) -> list[str | Path]:
    xvfb_run = shutil.which("xvfb-run")
    if xvfb_run:
        return [xvfb_run, "--auto-servernum", f"--server-args={XVFB_SCREEN}", blender]
    has_display = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    if sys.platform == "linux" and not has_display:
        pytest.fail("A Blender with a window needs a display. Install xvfb.")
    return [blender]


@pytest.fixture(scope="session")
def windowed_blender(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveBlender]:
    folder = tmp_path_factory.mktemp("windowed-blender")
    yield from serve_blender(on_a_display(blender), folder)


@pytest.fixture(scope="session")
def scratch_blender(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveBlender]:
    folder = tmp_path_factory.mktemp("scratch-blender")
    yield from serve_blender(on_a_display(blender), folder)


@pytest.fixture
def describe_image(
    live_blender: LiveBlender, tmp_path: Path
) -> Callable[[bytes], dict[str, Any]]:
    source = (BLENDER_SCRIPTS / "describe_image.py").read_text()
    path = tmp_path / "described-image"

    def describe(image: bytes) -> dict[str, Any]:
        path.write_bytes(image)
        return live_blender.run(f"{source}\n\nresult = describe_image({str(path)!r})\n")

    return describe


@pytest.fixture
def unused_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return listener.getsockname()[1]


@contextmanager
def serving(handle: Callable[[socket.socket], None]) -> Iterator[int]:
    stopped = threading.Event()

    def serve(connection: socket.socket) -> None:
        with connection, contextlib.suppress(OSError):
            handle(connection)

    def accept() -> None:
        while not stopped.is_set():
            with contextlib.suppress(TimeoutError):
                connection, _ = listener.accept()
                threads.append(threading.Thread(target=serve, args=(connection,)))
                threads[-1].start()

    threads = [threading.Thread(target=accept)]
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(0.05)
        threads[0].start()
        try:
            yield listener.getsockname()[1]
        finally:
            stopped.set()
            for thread in threads:
                thread.join()


@pytest.fixture
def service() -> Service:
    return serving


@contextmanager
def answering(answer: bytes | None) -> Iterator[tuple[int, list[bytes]]]:
    requests: list[bytes] = []

    def handle(connection: socket.socket) -> None:
        request = bytearray()
        while not request.endswith(b"\0"):
            chunk = connection.recv(65536)
            if not chunk:
                return
            request += chunk
        if request == HELLO_REQUEST:
            connection.sendall(HELLO_ANSWER)
            return
        requests.append(bytes(request))
        if answer is not None:
            connection.sendall(answer)
            return
        while connection.recv(65536):
            pass

    with serving(handle) as port:
        yield port, requests


@pytest.fixture
def addon_answering() -> AddonAnswering:
    return answering
