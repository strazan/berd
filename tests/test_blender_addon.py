import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from blendercloud import blender_addon
from blendercloud.blender_addon import AddonError, State
from blendercloud.cli import main
from blendercloud.core.live_blender import (
    PORT_VARIABLE,
    BlenderUnreachableError,
    LiveBlender,
)
from blendercloud.core.look import look

START_SECONDS = 120
BLENDER_SECONDS = 120
JPEG_MAGIC = b"\xff\xd8\xff"
MODULE = "bl_ext.user_default.blendercloud"
ADDON_FILES = ["__init__.py", "blender_manifest.toml", "python_socket.py"]
SWITCH_OFF = f"""
import addon_utils
import bpy

addon_utils.disable({MODULE!r}, default_set=True)
bpy.ops.wm.save_userpref()
"""
SWITCH_OFF_WHILE_OPEN = f"""
import addon_utils

addon_utils.disable({MODULE!r})
"""
TAKE_THE_PORT = f"""
import os
import socket

socket.create_server(("127.0.0.1", int(os.environ[{PORT_VARIABLE!r}])))
print("the port is free")
"""
BLENDER_THAT_FAILS = f"""#!{sys.executable}
import sys

print("Blender cannot read its preferences")
sys.exit(3)
"""
BLENDER_THAT_REPORTS_NOTHING = f"""#!{sys.executable}
print("Blender 5.2.5 LTS")
"""
BLENDER_THAT_TAKES_NO_ADDON = f"""#!{sys.executable}
import json
import sys
from pathlib import Path

if "--command" in sys.argv:
    print('Converting py args: enum "user_default" not found')
else:
    Path(sys.argv[-1]).write_text(json.dumps({{"enabled": False, "folder": None}}))
"""


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "blender-user"
    monkeypatch.setenv("BLENDER_USER_RESOURCES", str(folder))
    return folder


@pytest.fixture
def addon_folder(settings: Path) -> Path:
    return settings / "extensions" / "user_default" / "blendercloud"


def addon(blender: Path) -> int:
    return main(["blender", "addon", "--blender", str(blender)])


def run_in_blender(blender: Path, code: str) -> str:
    return subprocess.run(
        [blender, "--background", "--python-exit-code", "1", "--python-expr", code],
        check=True,
        capture_output=True,
        text=True,
        timeout=BLENDER_SECONDS,
    ).stdout


def files_under(folder: Path) -> dict[Path, tuple[bytes, int]]:
    return {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def stand_in(folder: Path, script: str) -> Path:
    blender = folder / "blender"
    blender.write_text(script)
    blender.chmod(0o755)
    return blender


@contextmanager
def open_blender(command: list[str | Path], port: int, log: Path) -> Iterator[None]:
    with log.open("w") as output:
        process = subprocess.Popen(
            command,
            env={**os.environ, PORT_VARIABLE: str(port)},
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        yield
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        process.wait()


def wait_until_it_answers(blender: LiveBlender, log: Path) -> None:
    deadline = time.monotonic() + START_SECONDS
    while True:
        try:
            blender.run("")
            return
        except BlenderUnreachableError:
            if time.monotonic() > deadline:
                pytest.fail(f"Blender did not answer on its port:\n{log.read_text()}")
            time.sleep(0.1)


def wait_until_it_says(log: Path, line: str) -> None:
    deadline = time.monotonic() + START_SECONDS
    while line not in log.read_text():
        if time.monotonic() > deadline:
            pytest.fail(f"Blender did not say {line!r}:\n{log.read_text()}")
        time.sleep(0.1)


def test_addon_command_puts_the_addon_into_the_blender_and_switches_it_on(
    blender: Path, addon_folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert addon(blender) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out) == {
        "blender": str(blender),
        "addon": str(addon_folder),
        "changed": True,
    }
    assert captured.err == (
        "A Blender that is open now has the add-on from its next start.\n"
    )
    assert blender_addon.state_of(blender) == State(enabled=True, folder=addon_folder)
    installed = {name: (addon_folder / name).read_bytes() for name in ADDON_FILES}
    assert installed == blender_addon.shipped()


def test_second_run_changes_no_file_and_says_so(
    blender: Path, settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    addon(blender)
    before = files_under(settings)
    capsys.readouterr()

    assert addon(blender) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out)["changed"] is False
    assert captured.err == ""
    assert files_under(settings) == before


def test_blender_with_a_window_answers_bcloud_until_the_addon_is_switched_off(
    blender: Path,
    blender_with_a_window: list[str | Path],
    settings: Path,
    unused_port: int,
    tmp_path: Path,
) -> None:
    addon(blender)
    log = tmp_path / "blender.log"
    open_one = LiveBlender(port=unused_port)

    with open_blender(blender_with_a_window, unused_port, log):
        wait_until_it_answers(open_one, log)
        state = open_one.run(
            "import bpy\nresult = {'background': bpy.app.background, "
            "'windows': len(bpy.context.window_manager.windows)}"
        )
        image = look("viewport", open_one).image
        open_one.run(SWITCH_OFF_WHILE_OPEN)

        with pytest.raises(BlenderUnreachableError, match="No Blender is listening"):
            open_one.run("")

    assert state == {"background": False, "windows": 1}
    assert image.startswith(JPEG_MAGIC)


def test_blender_in_the_background_with_the_addon_ends_and_leaves_the_port_free(
    blender: Path, settings: Path, unused_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    addon(blender)
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))

    assert "the port is free" in run_in_blender(blender, TAKE_THE_PORT)


def test_blender_that_finds_its_port_taken_answers_once_the_port_is_free(
    blender: Path,
    blender_with_a_window: list[str | Path],
    settings: Path,
    tmp_path: Path,
) -> None:
    addon(blender)
    log = tmp_path / "blender.log"

    with socket.create_server(("127.0.0.1", 0)) as another_blender:
        port = another_blender.getsockname()[1]
        with open_blender(blender_with_a_window, port, log):
            wait_until_it_says(log, "the port for bcloud is taken")
            another_blender.close()

            wait_until_it_answers(LiveBlender(port=port), log)

    assert log.read_text().count("the port for bcloud is taken") == 1


@pytest.mark.parametrize("damage", ["changed", "switched off", "deleted"])
def test_addon_that_is_no_longer_whole_is_put_back(
    blender: Path,
    addon_folder: Path,
    capsys: pytest.CaptureFixture[str],
    damage: str,
) -> None:
    addon(blender)
    if damage == "changed":
        (addon_folder / "python_socket.py").write_text("an older bcloud wrote this")
    elif damage == "switched off":
        run_in_blender(blender, SWITCH_OFF)
    else:
        (addon_folder / "__init__.py").unlink()
    capsys.readouterr()

    assert addon(blender) == 0

    assert json.loads(capsys.readouterr().out)["changed"] is True
    assert blender_addon.state_of(blender) == State(enabled=True, folder=addon_folder)
    installed = {name: (addon_folder / name).read_bytes() for name in ADDON_FILES}
    assert installed == blender_addon.shipped()


def test_blender_accepts_the_package_as_an_extension(
    blender: Path, settings: Path, tmp_path: Path
) -> None:
    package = tmp_path / "blendercloud.zip"
    package.write_bytes(blender_addon.archive(blender_addon.shipped()))

    validated = subprocess.run(
        [blender, "--command", "extension", "validate", package],
        capture_output=True,
        text=True,
        timeout=BLENDER_SECONDS,
    )

    assert validated.returncode == 0, validated.stdout
    assert "Success parsing TOML" in validated.stdout
    assert sorted(zipfile.ZipFile(package).namelist()) == ADDON_FILES


@pytest.mark.parametrize(
    ("package_version", "addon_version"),
    [
        ("0.1.0", "0.1.0"),
        ("1.4", "1.4.0"),
        ("2.0.1rc1", "2.0.1"),
        ("3.0.2.post1", "3.0.2"),
    ],
)
def test_addon_has_the_release_of_the_package_as_its_version(
    monkeypatch: pytest.MonkeyPatch, package_version: str, addon_version: str
) -> None:
    monkeypatch.setattr(blender_addon, "version", lambda package: package_version)

    manifest = blender_addon.shipped()["blender_manifest.toml"].decode()

    assert f'\nversion = "{addon_version}"\n' in manifest


def test_addon_command_takes_the_blender_bcloud_renders_with(
    blender: Path,
    addon_folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(blender_addon, "chosen_blender", lambda named: named or blender)

    assert main(["blender", "addon"]) == 0

    assert json.loads(capsys.readouterr().out)["blender"] == str(blender)
    assert (addon_folder / "__init__.py").is_file()


def test_blender_that_is_not_there_is_named_with_the_way_to_get_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "no-blender"

    assert addon(missing) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"bcloud blender addon: Blender was not found as '{missing}'. "
        "`bcloud blender install` installs one, and --blender names another.\n"
    )


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        (
            BLENDER_THAT_FAILS,
            "{blender} exited with status 3:\nBlender cannot read its preferences\n",
        ),
        (
            BLENDER_THAT_REPORTS_NOTHING,
            "{blender} did not say which add-ons it has. It said:\nBlender 5.2.5 LTS\n",
        ),
        (
            BLENDER_THAT_TAKES_NO_ADDON,
            "{blender} did not take the add-on. It said:\n"
            'Converting py args: enum "user_default" not found\n',
        ),
    ],
)
def test_blender_that_does_not_take_the_addon_fails_the_command_with_what_it_said(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], script: str, reason: str
) -> None:
    blender = stand_in(tmp_path, script)

    assert addon(blender) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"bcloud blender addon: {reason.format(blender=blender)}"


def test_blender_that_does_not_end_is_given_up_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blender = stand_in(tmp_path, f"#!{sys.executable}\nimport time\ntime.sleep(60)\n")
    monkeypatch.setattr(blender_addon, "BLENDER_SECONDS", 0.5)

    with pytest.raises(AddonError, match=r"did not run: .* timed out after 0\.5 sec"):
        blender_addon.install(blender)
