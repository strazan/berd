import base64
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import FrameType
from typing import Any

import modal
import pytest
from azure.core.credentials import AccessToken
from modal.exception import NotFoundError
from modal.volume import FileEntryType

from berd import blender_executable, blender_scripts, workstation
from berd.backends import modal_app
from berd.backends.modal_app import APP_NAME
from berd.backends.modal_expiry import STORAGES
from berd.backends.modal_registers import counts_of, registers_of
from berd.backends.modal_sweep import REGISTER
from berd.core import azure_storage, modal_storage
from berd.core.azure_storage import AzureBlobStorage
from berd.core.blender_lock import pinned_version
from berd.core.live_blender import (
    HELLO,
    PORT_VARIABLE,
    BlenderUnreachableError,
    LiveBlender,
)
from berd.core.local_storage import STAGING_DIRECTORY, LocalFolderStorage
from berd.core.modal_storage import ModalVolumeStorage, MountedVolumeStorage
from berd.core.storage import ObjectNotFoundError, Storage
from berd.core.storage_setting import storage_named
from berd.core.wire_formats import OFFICIAL
from berd.workstation_blender import use_workstation

BLENDER_OVERRIDE_VARIABLE = "BERD_BLENDER"
BLENDER_TIMEOUT_SECONDS = 120
BLENDER_SCRIPTS = Path(__file__).resolve().parent / "blender_scripts"
NO_GPU_OF_THIS_MACHINE = BLENDER_SCRIPTS / "no_gpu_of_this_machine"
PYTHON_SOCKET = Path(blender_scripts.__file__).with_name("python_socket.py")
XVFB_SCREEN = "-screen 0 1280x800x24"
HELLO_REQUEST = OFFICIAL.request(HELLO)
HELLO_ANSWER = b'{"status": "ok", "result": {}}\0'
SCENE_SIZE = (96, 54)
SLOW_SCENE_SIZE = (1920, 1080)
SLOW_SCENE_THREADS = 1
SLOW_SCENE_FRAMES = 40
HEAVY_SCENE_SAMPLES = 1024
STARTUP_SCENE_SIZE = (640, 360)
SET_STARTUP_SCENE_SIZE = f"""
import bpy

render = bpy.context.scene.render
render.resolution_x, render.resolution_y = {STARTUP_SCENE_SIZE}
"""
BUILD_SCENE = """
import sys

import bpy

path, width, height, threads, samples = sys.argv[sys.argv.index("--") + 1 :]
scene = bpy.context.scene
scene.render.engine = "CYCLES"
if int(threads):
    scene.render.threads_mode = "FIXED"
    scene.render.threads = int(threads)
scene.cycles.samples = 4
if int(samples):
    scene.cycles.samples = int(samples)
    scene.cycles.use_adaptive_sampling = False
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
SET_GPU_COMPUTE = """
import sys

import bpy

bpy.context.scene.cycles.device = "GPU"
bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])
"""
VIDEO_STREAM_ENTRIES = (
    "stream=codec_name,pix_fmt,width,height,r_frame_rate,nb_read_frames,color_space"
)
AZURITE_FOLDER = Path(__file__).resolve().parent / "azurite"
AZURITE = AZURITE_FOLDER / "node_modules" / ".bin" / "azurite-blob"
AZURITE_ACCOUNT = "devstoreaccount1"
AZURITE_ACCOUNT_KEY = "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw=="
AZURITE_LISTENS = re.compile(r"successfully listens on (\S+)")
AZURITE_TIMEOUT_SECONDS = 60
CERTIFICATE_TIMEOUT_SECONDS = 60
TOKEN_LIFETIME_SECONDS = 3600
TOKEN_CLAIMS = {
    "aud": "https://storage.azure.com",
    "iss": "https://sts.windows.net/00000000-0000-0000-0000-000000000000/",
    "oid": "11111111-1111-1111-1111-111111111111",
    "tid": "00000000-0000-0000-0000-000000000000",
}
CLOUD_ACCOUNT_VARIABLE = "BERD_TEST_AZURE_ACCOUNT"
FOLDER = "folder"
MODAL_MARKER = "modal"
MODAL_TOKEN_VARIABLES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
NO_MODAL_TOKEN = f"needs Modal: set {' and '.join(MODAL_TOKEN_VARIABLES)} to run it"
PLACE_IN_THE_RUN = "place among the tests of the run"
ONE_PROCESS_FOR_MODAL = (
    f"{' and '.join(MODAL_TOKEN_VARIABLES)} are set: the tests run in one process, "
    "one after another, so the tests that need Modal do"
)
MODAL_TEST_SECONDS = 300
MODAL_VOLUME = "modal"
MOUNTED_VOLUME = "mounted-volume"
MODAL_TEST_NAME = "berd-test-"
MODAL_LEFTOVER_AFTER = timedelta(hours=1)
MODAL_CONFIG_VARIABLE = "MODAL_CONFIG_PATH"
NO_MODAL_CONFIG = "/no-such-folder/modal.toml"
MAKE_LINKS = ["test_link_serves_the_object"]
AZURE_STORAGES = {
    "azure-key": "azure_storage_with_the_account_key",
    "azure-identity": "azure_storage_with_an_identity",
}
if os.environ.get(CLOUD_ACCOUNT_VARIABLE):
    AZURE_STORAGES["azure-cloud"] = "azure_storage_in_the_cloud"

AddonAnswering = Callable[
    [bytes | None], AbstractContextManager[tuple[int, list[bytes]]]
]
Service = Callable[[Callable[[socket.socket], None]], AbstractContextManager[int]]


def has_modal_token() -> bool:
    return all(os.environ.get(name) for name in MODAL_TOKEN_VARIABLES)


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: pytest.Config) -> None:
    if has_modal_token():
        config.option.numprocesses = 0


def pytest_report_header() -> str | None:
    return ONE_PROCESS_FOR_MODAL if has_modal_token() else None


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if has_modal_token():
        return
    for place, item in enumerate(items):
        if item.get_closest_marker(MODAL_MARKER):
            item.add_marker(pytest.mark.skip(reason=NO_MODAL_TOKEN))
            item.user_properties.append((PLACE_IN_THE_RUN, place))


def not_run_for_modal(terminalreporter: pytest.TerminalReporter) -> list[str]:
    not_run = [
        (dict(report.user_properties)[PLACE_IN_THE_RUN], report.nodeid)
        for report in terminalreporter.stats.get("skipped", [])
        if PLACE_IN_THE_RUN in dict(report.user_properties)
    ]
    return [test for _, test in sorted(not_run)]


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    not_run = not_run_for_modal(terminalreporter)
    if not not_run:
        return
    title = (
        "NOT RUN: 1 test that needs Modal"
        if len(not_run) == 1
        else f"NOT RUN: {len(not_run)} tests that need Modal"
    )
    reason = f"{' and '.join(MODAL_TOKEN_VARIABLES)} are not both set"
    terminalreporter.section(title, yellow=True)
    terminalreporter.write_line(
        f"{reason}, so nothing here was checked against Modal. Skipped, not passed:"
    )
    for test in not_run:
        terminalreporter.write_line(f"  {test}")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        terminalreporter.write_line(
            f"::warning title={title}::{reason} in this run, "
            "so nothing was checked against Modal."
        )


@contextmanager
def ending_in_time(item: pytest.Item, part: str) -> Iterator[None]:
    marker = item.get_closest_marker(MODAL_MARKER)
    if marker is None or not hasattr(signal, "SIGALRM"):
        yield
        return
    seconds = marker.kwargs.get("seconds", MODAL_TEST_SECONDS)

    def stop_the_test(signal_number: int, frame: FrameType | None) -> None:
        pytest.fail(
            f"The {part} of this test that needs Modal took longer than {seconds} "
            "seconds and was stopped. What it was waiting for is the last line of "
            "the traceback."
        )

    before = signal.signal(signal.SIGALRM, stop_the_test)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Iterator[None]:
    with ending_in_time(item, "setup"):
        return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Iterator[None]:
    with ending_in_time(item, "body"):
        return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    with ending_in_time(item, "teardown"):
        return (yield)


@pytest.fixture(scope="session", autouse=True)
def no_blender_of_the_tests_lists_a_gpu_of_this_machine() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("BLENDER_SYSTEM_SCRIPTS", str(NO_GPU_OF_THIS_MACHINE))
        yield


@pytest.fixture(autouse=True)
def modal_token_only_for_marked_tests(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if request.node.get_closest_marker(MODAL_MARKER) is None:
        for name in MODAL_TOKEN_VARIABLES:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv(MODAL_CONFIG_VARIABLE, NO_MODAL_CONFIG)
        monkeypatch.setattr(modal.config, "_user_config", {})


@pytest.fixture(autouse=True)
def registers_of_its_own_for_a_marked_test(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    if request.node.get_closest_marker(MODAL_MARKER) is None:
        yield
        return
    own = f"{MODAL_TEST_NAME}{uuid.uuid4().hex[:12]}"
    instead = {REGISTER: f"{own}-jobs", STORAGES: f"{own}-storages"}
    opened = set()
    dict_named = modal.Dict.from_name

    def not_a_register_of_the_workspace(name: str, **settings: Any) -> modal.Dict:
        if name in instead:
            opened.add(instead[name])
        return dict_named(instead.get(name, name), **settings)

    monkeypatch.setattr(modal.Dict, "from_name", not_a_register_of_the_workspace)
    try:
        yield
    finally:
        for name in opened:
            modal.Dict.objects.delete(name, allow_missing=True)


def media_tool(name: str) -> Path:
    executable = shutil.which(name)
    if executable is None:
        pytest.fail(f"No {name} on PATH. Install ffmpeg to run the video tests.")
    return Path(executable)


@pytest.fixture(scope="session")
def uv() -> str:
    found = os.environ.get("UV") or shutil.which("uv")
    if found is None:
        pytest.fail("No uv to build and install the package with.")
    return found


@pytest.fixture(scope="session")
def blender_version() -> str:
    return pinned_version()


@pytest.fixture(scope="session")
def blender() -> Path:
    override = os.environ.get(BLENDER_OVERRIDE_VARIABLE)
    executable = Path(override) if override else blender_executable.installed_blender()
    if executable is None or not executable.is_file():
        pytest.fail(
            f"No Blender at {executable or blender_executable.install_root()}. "
            "Run `uv run berd blender install` "
            f"or point {BLENDER_OVERRIDE_VARIABLE} at a Blender executable."
        )
    return executable


@pytest.fixture
def installed_stand_in(tmp_path: Path) -> tuple[Path, Path]:
    """A data folder of the user with a program in the place of the installed Blender.

    The program reports Blender 4.2.1, so a job that names another version is
    refused with the path of the program.
    """
    data_home = tmp_path / "data-home"
    build = blender_executable.pinned_build()
    executable = blender_executable.executable_of(
        build, data_home / blender_executable.INSTALL_FOLDER
    )
    executable.parent.mkdir(parents=True)
    executable.write_text(f"#!{sys.executable}\nprint('Blender 4.2.1 LTS')\n")
    executable.chmod(0o755)
    return data_home, executable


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


def build_scene(
    blender: Path,
    path: Path,
    size: tuple[int, int],
    threads: int = 0,
    samples: int = 0,
) -> Path:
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
            *map(str, size),
            str(threads),
            str(samples),
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    return path


@pytest.fixture(scope="session")
def scene_file(blender: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_scene(
        blender, tmp_path_factory.mktemp("scene") / "scene.blend", SCENE_SIZE
    )


@pytest.fixture(scope="session")
def project_template(
    blender: Path, scene_size: tuple[int, int], tmp_path_factory: pytest.TempPathFactory
) -> Path:
    project = tmp_path_factory.mktemp("project-template") / "project"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            BLENDER_SCRIPTS / "build_project.py",
            "--",
            project,
            *map(str, scene_size),
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    return project


@pytest.fixture(scope="session")
def slow_scene_file(blender: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A scene whose frames take seconds each and little to render.

    Blender renders it on one thread, so a frame takes about as long on any
    machine, and a worker on Modal is billed for the cores it asks for and no more.
    """
    return build_scene(
        blender,
        tmp_path_factory.mktemp("slow-scene") / "scene.blend",
        SLOW_SCENE_SIZE,
        SLOW_SCENE_THREADS,
    )


@pytest.fixture(scope="session")
def slow_scene_frames() -> int:
    """So many frames of the slow scene that one chunk of them lasts over a minute.

    A test that stops a job while it renders gives it this chunk: the stop
    takes some seconds, up to half a minute through the sweep, and the test
    means to see the job stopped and not ended.
    """
    return SLOW_SCENE_FRAMES


@pytest.fixture(scope="session")
def heavy_scene_file(blender: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A scene of which no frame is done within minutes, on any machine.

    The slow scene with 256 times its samples, each of them rendered: a frame
    of the slow scene takes 2.7 seconds on a worker on Modal.
    """
    return build_scene(
        blender,
        tmp_path_factory.mktemp("heavy-scene") / "scene.blend",
        SLOW_SCENE_SIZE,
        SLOW_SCENE_THREADS,
        HEAVY_SCENE_SAMPLES,
    )


@pytest.fixture(scope="session")
def gpu_scene_file(
    blender: Path, scene_file: Path, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    path = tmp_path_factory.mktemp("gpu-scene") / "scene.blend"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            scene_file,
            "--python-exit-code",
            "1",
            "--python-expr",
            SET_GPU_COMPUTE,
            "--",
            path,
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
def blender_with_a_window(blender: Path) -> list[str | Path]:
    return on_a_display(blender)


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


def token_part(content: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(content).encode()).rstrip(b"=").decode()


class EmulatorIdentity:
    def get_token(self, *scopes: str, **options: object) -> AccessToken:
        now = int(time.time())
        expires = now + TOKEN_LIFETIME_SECONDS
        claims = {**TOKEN_CLAIMS, "iat": now, "nbf": now, "exp": expires}
        header = {"alg": "none", "typ": "JWT"}
        return AccessToken(
            f"{token_part(header)}.{token_part(claims)}.unsigned", expires
        )


def refuse_to_sign_in() -> None:
    pytest.fail(
        "A test tried to sign in to Azure. Tests use the storage emulator; only "
        f"with {CLOUD_ACCOUNT_VARIABLE} set do they sign in to an account."
    )


@pytest.fixture(autouse=True)
def machine_name_file(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    kept = tmp_path_factory.mktemp("data-folder") / "berd" / "workstation-name"
    monkeypatch.setattr(workstation, "name_file", lambda: kept)
    return kept


@pytest.fixture
def machine_has_a_modal_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workstation, "token_found", lambda: True)


@pytest.fixture(autouse=True)
def no_workstation_taken_by_an_earlier_test() -> Iterator[None]:
    yield
    use_workstation(None)


@pytest.fixture(autouse=True)
def no_sign_in_to_a_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    if not os.environ.get(CLOUD_ACCOUNT_VARIABLE):
        monkeypatch.setattr(azure_storage, "DefaultAzureCredential", refuse_to_sign_in)


@contextmanager
def serving_azurite(folder: Path, *options: str | Path) -> Iterator[str]:
    if not AZURITE.is_file():
        pytest.fail(
            f"No Azurite at {AZURITE}. Run "
            "`npm ci --prefix tests/azurite --ignore-scripts` "
            "to run the Azure Blob storage tests."
        )
    log_file = folder / "azurite.log"
    with log_file.open("w") as log:
        process = subprocess.Popen(
            [
                AZURITE,
                "--inMemoryPersistence",
                "--disableTelemetry",
                "--blobHost",
                "127.0.0.1",
                "--blobPort",
                "0",
                *options,
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=folder,
            start_new_session=True,
        )
    try:
        deadline = time.monotonic() + AZURITE_TIMEOUT_SECONDS
        while not (listens := AZURITE_LISTENS.search(log_file.read_text())):
            if process.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"Azurite did not start:\n{log_file.read_text()}")
            time.sleep(0.05)
        yield f"{listens[1]}/{AZURITE_ACCOUNT}"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        process.wait()


def in_a_new_container(
    account_url: str, account_key: str | None = None
) -> AzureBlobStorage:
    container = f"test-{uuid.uuid4().hex}"
    service, _ = azure_storage.account(account_url, account_key)
    service.create_container(container)
    return AzureBlobStorage(f"{account_url}/{container}", account_key)


@pytest.fixture(scope="session")
def azurite(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with serving_azurite(tmp_path_factory.mktemp("azurite")) as account_url:
        yield account_url


@pytest.fixture(scope="session")
def azurite_with_sign_in(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[str, Path]]:
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.fail(
            "No openssl on PATH. The Azure Blob storage tests make the "
            "certificate of the storage emulator with it."
        )
    folder = tmp_path_factory.mktemp("azurite-with-sign-in")
    certificate, key = folder / "certificate.pem", folder / "key.pem"
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            key,
            "-out",
            certificate,
            "-days",
            "2",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
        timeout=CERTIFICATE_TIMEOUT_SECONDS,
    )
    options = ("--oauth", "basic", "--cert", certificate, "--key", key)
    with serving_azurite(folder, *options) as account_url:
        yield account_url, certificate


@pytest.fixture
def azure_storage_with_the_account_key(azurite: str) -> AzureBlobStorage:
    return in_a_new_container(azurite, AZURITE_ACCOUNT_KEY)


@pytest.fixture
def azure_storage_with_an_identity(
    azurite_with_sign_in: tuple[str, Path],
    no_sign_in_to_a_cloud: None,
    monkeypatch: pytest.MonkeyPatch,
) -> AzureBlobStorage:
    account_url, certificate = azurite_with_sign_in
    trusting = ssl.create_default_context(cafile=certificate)
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=trusting))
    monkeypatch.setattr(urllib.request, "_opener", opener)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(certificate))
    monkeypatch.setattr(azure_storage, "DefaultAzureCredential", EmulatorIdentity)
    return in_a_new_container(account_url)


@pytest.fixture
def azure_storage_in_the_cloud() -> Iterator[AzureBlobStorage]:
    storage = in_a_new_container(os.environ[CLOUD_ACCOUNT_VARIABLE].rstrip("/"))
    yield storage
    account_url, container = azure_storage.split_container_url(storage.container_url)
    azure_storage.account(account_url, None)[0].delete_container(container)


@pytest.fixture(params=AZURE_STORAGES)
def azure_blob_storage(request: pytest.FixtureRequest) -> AzureBlobStorage:
    return request.getfixturevalue(AZURE_STORAGES[request.param])


def remove_from_modal(name: str) -> None:
    modal.Volume.objects.delete(name, allow_missing=True)
    modal.Dict.objects.delete(name, allow_missing=True)


@pytest.fixture(scope="session")
def no_modal_leftovers() -> None:
    old = datetime.now(UTC) - MODAL_LEFTOVER_AFTER
    for kind in (modal.Volume, modal.Dict):
        for leftover in kind.objects.list(created_before=old):
            if leftover.name.startswith(MODAL_TEST_NAME):
                remove_from_modal(leftover.name)


@pytest.fixture(scope="session")
def modal_app_that_serves_links() -> Iterator[str]:
    name = f"{MODAL_TEST_NAME}{uuid.uuid4().hex[:12]}"
    try:
        modal_app.deploy(name)
        yield name
    finally:
        stop_modal_app(name)


@pytest.fixture
def links_are_served(
    modal_app_that_serves_links: str, monkeypatch: pytest.MonkeyPatch
) -> str:
    monkeypatch.setattr(modal_storage, "LINKS_APP", modal_app_that_serves_links)
    return modal_storage.links_address(modal_app_that_serves_links)


@pytest.fixture
def modal_volume_storage(
    request: pytest.FixtureRequest, no_modal_leftovers: None
) -> Iterator[ModalVolumeStorage]:
    if request.node.originalname in MAKE_LINKS:
        request.getfixturevalue(links_are_served.__name__)
    name = f"{MODAL_TEST_NAME}{uuid.uuid4().hex[:12]}"
    yield storage_named(f"modal://{name}")
    remove_from_modal(name)


class DecidesHere(ModalVolumeStorage):
    def __init__(self, volume: str) -> None:
        super().__init__(volume)
        object.__setattr__(self, "created", {})
        object.__setattr__(self, "deciding", threading.Lock())
        object.__setattr__(self, "links", [])

    def serve_links_from(self, files: LocalFolderStorage) -> None:
        self.links.append(files)

    def link(self, key: str, expires_in: timedelta) -> str:
        return self.links[-1].link(key, expires_in)

    def _decide(self, key: str, data: bytes) -> bool:
        with self.deciding:
            if key in self.created:
                return False
            self.created[key] = data
            return True

    def _created(self, key: str) -> bytes:
        if key not in self.created:
            raise ObjectNotFoundError(f"No object at {key!r}")
        return self.created[key]

    def _forget(self, key: str) -> None:
        self.created.pop(key, None)


@pytest.fixture
def decides_here() -> DecidesHere:
    return DecidesHere("renders")


@pytest.fixture
def mounted_volume_storage(
    decides_here: DecidesHere, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> MountedVolumeStorage:
    monkeypatch.setattr(modal_storage, "commit", lambda volume: None)
    monkeypatch.setattr(modal_storage, "reload", lambda volume: None)
    files = LocalFolderStorage(tmp_path / "mount")
    decides_here.serve_links_from(files)
    return MountedVolumeStorage(decides_here, files)


@pytest.fixture
def leave_aside() -> Callable[[ModalVolumeStorage, str], str]:
    """Puts a file in the `.staging` of a folder of a Modal Volume, as a container
    that was stopped in the middle of a write leaves one."""

    def leave(storage: ModalVolumeStorage, folder: str) -> str:
        left = f"{folder}/{STAGING_DIRECTORY}/{uuid.uuid4().hex}"
        with modal.Volume.from_name(storage.volume).batch_upload() as batch:
            batch.put_file(io.BytesIO(b"half a frame"), left)
        return left

    return leave


@pytest.fixture
def left_aside() -> Callable[[ModalVolumeStorage, str], list[str]]:
    def found(storage: ModalVolumeStorage, folder: str) -> list[str]:
        volume = modal.Volume.from_name(storage.volume)
        try:
            entries = volume.listdir(f"{folder}/{STAGING_DIRECTORY}", recursive=True)
        except (FileNotFoundError, NotFoundError):
            return []
        return sorted(
            entry.path for entry in entries if entry.type is FileEntryType.FILE
        )

    return found


def stop_modal_app(name: str) -> None:
    with contextlib.suppress(NotFoundError):
        modal.App.lookup(name).stop()
    for register in (*registers_of(name), counts_of(name)):
        modal.Dict.objects.delete(register, allow_missing=True)


@pytest.fixture
def modal_app_name() -> Iterator[str]:
    name = f"{APP_NAME}-test-{uuid.uuid4().hex[:12]}"
    try:
        yield name
    finally:
        stop_modal_app(name)


@pytest.fixture
def deployed_app(modal_app_name: str) -> str:
    modal_app.deploy(modal_app_name)
    return modal_app_name


@pytest.fixture(
    params=[
        FOLDER,
        *AZURE_STORAGES,
        pytest.param(MODAL_VOLUME, marks=pytest.mark.modal),
        MOUNTED_VOLUME,
    ]
)
def each_storage(request: pytest.FixtureRequest, tmp_path: Path) -> Storage:
    if request.param == FOLDER:
        return LocalFolderStorage(tmp_path / "storage")
    if request.param == MOUNTED_VOLUME:
        return request.getfixturevalue("mounted_volume_storage")
    if request.param == MODAL_VOLUME:
        return request.getfixturevalue("modal_volume_storage")
    return request.getfixturevalue(AZURE_STORAGES[request.param])


def serve_python_socket(
    command: list[str | Path], folder: Path
) -> Iterator[LiveBlender]:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    log_file = folder / "blender.log"
    with log_file.open("w") as log:
        process = subprocess.Popen(
            [*command, "--factory-startup", "--python", PYTHON_SOCKET],
            env={**os.environ, PORT_VARIABLE: str(port)},
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    blender = LiveBlender(port=port)
    try:
        deadline = time.monotonic() + BLENDER_TIMEOUT_SECONDS
        while True:
            try:
                blender.run("")
                break
            except BlenderUnreachableError:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(
                        f"Blender did not answer on its port:\n{log_file.read_text()}"
                    )
                time.sleep(0.1)
        yield blender
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        process.wait()


@pytest.fixture(scope="session")
def blender_on_its_port(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveBlender]:
    folder = tmp_path_factory.mktemp("python-socket")
    yield from serve_python_socket([blender, "--background"], folder)


@pytest.fixture(scope="session")
def windowed_blender_on_its_port(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveBlender]:
    folder = tmp_path_factory.mktemp("python-socket-window")
    yield from serve_python_socket(on_a_display(blender), folder)


@pytest.fixture(scope="session")
def blender_that_opens_scenes(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[LiveBlender]:
    folder = tmp_path_factory.mktemp("python-socket-scenes")
    yield from serve_python_socket(on_a_display(blender), folder)


@pytest.fixture(scope="session")
def built_scene_with_scripts(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Path]:
    folder = tmp_path_factory.mktemp("scene-with-scripts")
    scene, notes = folder / "scripts.blend", folder / "ran"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            BLENDER_SCRIPTS / "build_scene_with_scripts.py",
            "--",
            scene,
            notes,
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    return scene, notes


@pytest.fixture
def scene_with_scripts(built_scene_with_scripts: tuple[Path, Path]) -> Path:
    scene, notes = built_scene_with_scripts
    notes.unlink(missing_ok=True)
    return scene


@pytest.fixture
def scripts_that_ran(
    built_scene_with_scripts: tuple[Path, Path],
) -> Callable[[], set[str]]:
    _, notes = built_scene_with_scripts

    def ran() -> set[str]:
        return set(notes.read_text().splitlines()) if notes.exists() else set()

    return ran


@pytest.fixture(scope="session")
def blender_told_to_run_scripts(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    path = tmp_path_factory.mktemp("blender-told-to-run-scripts") / "blender"
    path.write_text(
        f'#!/bin/sh\nexec {shlex.quote(str(blender))} --enable-autoexec "$@"\n'
    )
    path.chmod(0o755)
    return path


@pytest.fixture
def listening_blender_told_to_run_scripts(
    blender_told_to_run_scripts: Path, tmp_path: Path
) -> Iterator[LiveBlender]:
    yield from serve_python_socket(
        [blender_told_to_run_scripts, "--background"], tmp_path
    )


@pytest.fixture(scope="session")
def scene_with_a_monkey(
    blender: Path, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    folder = tmp_path_factory.mktemp("scene-with-a-monkey")
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            BLENDER_SCRIPTS / "build_scene_with_a_monkey.py",
            "--",
            folder,
        ],
        check=True,
        capture_output=True,
    )
    return folder / "monkey.blend"


@pytest.fixture(scope="session")
def scene_with_files(blender: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("scene-with-files")
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            BLENDER_SCRIPTS / "build_scene_with_files.py",
            "--",
            folder,
        ],
        check=True,
        capture_output=True,
    )
    for backup in folder.rglob("*.blend1"):
        backup.unlink()
    return folder / "project" / "launch.blend"
