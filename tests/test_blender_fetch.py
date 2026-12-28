import json
import signal
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from tests.test_cli import SNAPSHOT_ID, wait_until
from tests.test_render_sign_in import (
    SHOWN_BY_MODAL,
    SIGNING_IN_FOR_A_GPU,
    SignIn,
    stand_in_for_modals_sign_in,
)
from tests.test_scene_render import ModalThatRenders, saved_without_blender
from tests.test_setup import program

from berd import blender_executable, blender_fetch, cli, operations, render_sign_in
from berd.blender_executable import BLENDER_VARIABLE, executable_of, pinned_build
from berd.cli import main
from berd.core.blender_lock import pinned_version
from berd.core.local_storage import LocalFolderStorage
from berd.core.storage import Storage
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.operations import OperationError

FETCH = f"""#!{sys.executable}
import signal
import sys
import time
from pathlib import Path

folder = Path(sys.argv[1])
(folder / "started").touch()
print('{{"version": "on stdout"}}')
print("Downloading https://download.blender.org/blender.tar.xz", file=sys.stderr, flush=True)
try:
    while not (folder / "delivered").exists():
        time.sleep(0.01)
except KeyboardInterrupt:
    (folder / "stopped").write_text("at Ctrl-C")
    raise
print("Unpacking blender.tar.xz", file=sys.stderr, flush=True)
if (folder / "fails").exists():
    print("berd blender install: The disk is full.", file=sys.stderr)
    sys.exit(1)
(folder / "installed").touch()
"""
BLENDER_ON_PATH = f"""#!{sys.executable}
print("Blender VERSION LTS")
"""
THE_FETCH = list(blender_fetch.FETCH)
VERSION = pinned_version()
MEGABYTES = pinned_build().size // (1024 * 1024)
FETCHING = (
    f"This machine has no Blender {VERSION}, which saves the snapshot of a scene "
    f"file. Fetching it in the background: a download of {MEGABYTES} MB."
)
DOWNLOADING = "Downloading https://download.blender.org/blender.tar.xz"
UNPACKING = "Unpacking blender.tar.xz"
IN_PLACE = f"Blender {VERSION} is in place."
NOT_IN_PLACE = (
    f"Blender {VERSION} did not get in place, so nothing saves the snapshot of the "
    "scene file. The lines above say why. The same command tries again, and "
    f"BERD_BLENDER names a Blender {VERSION} that is on this machine already."
)


@dataclass
class Machine:
    folder: Path
    data_home: Path
    tools: Path

    def deliver(self) -> None:
        (self.folder / "delivered").touch()

    def fails(self) -> None:
        (self.folder / "fails").touch()

    def has(self, what: str) -> bool:
        return (self.folder / what).exists()

    def blender_on_path(self, version: str) -> Path:
        return program(
            self.tools / "blender", BLENDER_ON_PATH.replace("VERSION", version)
        )

    def installed_by_berd(self) -> Path:
        installed = executable_of(pinned_build(), self.data_home / "berd" / "blender")
        return program(installed, BLENDER_ON_PATH.replace("VERSION", VERSION))


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    folder, data_home, tools = (
        tmp_path / name for name in ("fetch", "data-home", "tools")
    )
    for made in (folder, data_home, tools):
        made.mkdir()
    stand_in = program(folder / "fetch-blender", FETCH)
    monkeypatch.setattr(blender_fetch, "FETCH", [stand_in, folder])
    monkeypatch.setattr(blender_fetch, "LISTEN_SECONDS", 0.01)
    monkeypatch.setenv(blender_executable.DATA_HOME_VARIABLE, str(data_home))
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    return Machine(folder, data_home, tools)


@pytest.fixture
def sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SignIn:
    return stand_in_for_modals_sign_in(tmp_path, monkeypatch)


@pytest.fixture
def on_modal() -> Iterator[ModalThatRenders]:
    on_modal = ModalThatRenders()
    yield on_modal
    on_modal.answers_after_all.set()


@pytest.fixture
def render_without_blender(
    on_modal: ModalThatRenders, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Storage:
    storage = LocalFolderStorage(tmp_path / "storage")

    def backend_on_the_stand_in(storage: Storage, *settings: object) -> object:
        return on_modal.backend(storage, gpu=settings[-1])

    monkeypatch.setattr(cli, "chosen_storage", lambda setting=None: storage)
    monkeypatch.setattr(cli, "backend_for", backend_on_the_stand_in)
    monkeypatch.setattr(operations, "snapshot", saved_without_blender)
    return storage


def test_machine_without_a_blender_fetches_the_pinned_one(machine: Machine) -> None:
    assert blender_fetch.blender_to_fetch() == pinned_build()


def test_blender_of_another_version_on_the_path_does_not_stand_in_for_the_pinned_one(
    machine: Machine,
) -> None:
    machine.blender_on_path("4.2.1")

    assert blender_fetch.blender_to_fetch() == pinned_build()


@pytest.mark.parametrize("there", ["installed by berd", "on the path", "named"])
def test_machine_with_the_blender_berd_renders_with_fetches_none(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, there: str
) -> None:
    said: list[str] = []
    if there == "installed by berd":
        machine.installed_by_berd()
    elif there == "on the path":
        machine.blender_on_path(VERSION)
    else:
        monkeypatch.setenv(BLENDER_VARIABLE, "/studio/blender")

    with blender_fetch.blender_coming(said.append) as wait_until_in_place:
        wait_until_in_place()

    assert blender_fetch.blender_to_fetch() is None
    assert said == []
    assert not machine.has("started")


def test_fetch_says_what_the_install_says_and_ends_when_blender_is_in_place(
    machine: Machine,
) -> None:
    said: list[str] = []

    def heard_the_download(line: str) -> None:
        said.append(line)
        if line == DOWNLOADING:
            machine.deliver()

    with blender_fetch.blender_coming(heard_the_download) as wait_until_in_place:
        wait_until_in_place()

    assert said == [FETCHING, DOWNLOADING, UNPACKING, IN_PLACE]
    assert machine.has("installed")


def test_fetch_that_fails_says_its_lines_and_saves_no_snapshot(
    machine: Machine,
    render_without_blender: Storage,
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    machine.fails()
    machine.deliver()

    exit_status = main(["render", str(tmp_path / "launch.blend")])

    assert exit_status == 1
    assert capfd.readouterr() == (
        "",
        f"{FETCHING}\n{DOWNLOADING}\n{UNPACKING}\n"
        f"berd blender install: The disk is full.\nberd render: {NOT_IN_PLACE}\n",
    )
    assert list(render_without_blender.list()) == []


def test_blender_comes_while_modal_signs_in_and_its_lines_wait_for_the_sign_in(
    machine: Machine,
    render_without_blender: Storage,
    sign_in: SignIn,
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    sign_in.ends(once_there_is=machine.folder / "installed")
    machine.deliver()

    exit_status = main(["render", str(tmp_path / "launch.blend"), "--gpu"])

    out, error = capfd.readouterr()
    said = error.splitlines()
    assert exit_status == 0
    assert sign_in.started == 1
    assert said[:8] == [
        FETCHING,
        SIGNING_IN_FOR_A_GPU,
        SHOWN_BY_MODAL,
        "Signed in to Modal.",
        DOWNLOADING,
        UNPACKING,
        IN_PLACE,
        f"Saved snapshot {SNAPSHOT_ID} of None: frames 1 to 2 at 16 by 16, "
        "rendered with Cycles.",
    ]
    assert out.startswith("file://")


def test_render_that_cannot_sign_in_fetches_no_blender(
    machine: Machine,
    render_without_blender: Storage,
    sign_in: SignIn,
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    sign_in.at_a_terminal(False)

    assert main(["render", str(tmp_path / "launch.blend"), "--gpu"]) == 1

    assert capfd.readouterr().err.startswith("berd render: No Modal token was found")
    assert not machine.has("started")


def test_sign_in_that_fails_ends_the_fetch_as_ctrl_c_would(
    machine: Machine,
    render_without_blender: Storage,
    sign_in: SignIn,
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    sign_in.ends(1, "", once_there_is=machine.folder / "started")

    assert main(["render", str(tmp_path / "launch.blend"), "--gpu"]) == 1

    assert capfd.readouterr().err.splitlines()[0] == FETCHING
    assert (machine.folder / "stopped").read_text() == "at Ctrl-C"
    assert not machine.has("installed")


def test_ctrl_c_while_blender_comes_ends_the_fetch(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    class CtrlCOnceTheFetchRuns:
        @staticmethod
        def sleep(seconds: float) -> None:
            wait_until(lambda: machine.has("started"), "the fetch has started")
            raise KeyboardInterrupt

    monkeypatch.setattr(blender_fetch, "time", CtrlCOnceTheFetchRuns)

    with (
        pytest.raises(KeyboardInterrupt),
        blender_fetch.blender_coming(print) as wait_until_in_place,
    ):
        wait_until_in_place()

    assert (machine.folder / "stopped").read_text() == "at Ctrl-C"
    assert not machine.has("installed")


def test_fetch_that_does_not_end_at_ctrl_c_is_ended_all_the_same(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    deaf = program(
        machine.folder / "deaf",
        f"#!{sys.executable}\nimport signal, sys, time\nfrom pathlib import Path\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "Path(sys.argv[1], 'started').touch()\ntime.sleep(600)\n",
    )
    ended_with: list[int | None] = []
    stop = blender_fetch.stop

    def stopped(fetch: subprocess.Popen[bytes]) -> None:
        stop(fetch)
        ended_with.append(fetch.returncode)

    monkeypatch.setattr(blender_fetch, "FETCH", [deaf, machine.folder])
    monkeypatch.setattr(blender_fetch, "STOP_SECONDS", 0.2)
    monkeypatch.setattr(blender_fetch, "stop", stopped)

    with (
        pytest.raises(OperationError, match="the sign-in failed"),
        blender_fetch.blender_coming(print),
    ):
        wait_until(lambda: machine.has("started"), "the fetch has started")
        raise OperationError("the sign-in failed")

    assert ended_with == [-signal.SIGKILL]


def test_the_fetch_is_the_install_of_berd_blender_install(machine: Machine) -> None:
    installed = machine.installed_by_berd()

    fetched = subprocess.run(THE_FETCH, capture_output=True, text=True, timeout=60)

    assert [sys.executable, "-m", "berd.blender_executable"] == THE_FETCH
    assert (fetched.returncode, fetched.stderr) == (0, "")
    assert json.loads(fetched.stdout) == {
        "version": VERSION,
        "blender": str(installed),
        "source": None,
    }


def test_help_of_render_says_that_it_fetches_blender(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["render", "--help"])

    said = " ".join(capsys.readouterr().out.split())
    assert (
        "A machine without the Blender berd renders with gets it first, as "
        "`berd blender install` brings it"
    ) in said


def test_render_needs_no_storage_setting_to_fetch(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)

    assert render_sign_in.why_to_sign_in(None, None) is None
    assert blender_fetch.blender_to_fetch() is not None
