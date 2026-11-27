import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import certifi
import pytest

from blendercloud import blender_executable
from blendercloud.backends.modal_app import BLENDER_LIBRARIES
from blendercloud.blender_executable import (
    BLENDER_VARIABLE,
    LINUX_LIBRARIES,
    Format,
    InstallError,
    chosen_blender,
    executable_of,
    why_it_cannot_draw,
)
from blendercloud.cli import main
from blendercloud.core.blender_lock import PinnedBlender, pinned_blenders

WRONG_SHA256 = "0" * 64
VERSION = "5.2.5"
FOLDER = "blender-test"
MAC_EXECUTABLE = "Blender.app/Contents/MacOS/Blender"
LIBRARIES = (
    "\nBlender loads libraries of the system. On Debian and Ubuntu, as root: "
    "apt-get install --yes --no-install-recommends libegl1 libgl1 libice6 libsm6 "
    "libx11-6 libxext6 libxfixes3 libxi6 libxkbcommon0 libxrender1\n"
    "Then run this command again."
)
BLENDER = f"""#!{sys.executable}
import sys

if sys.argv[1:] == ["--version"]:
    print("Blender VERSION LTS")
    print("\\tbuild date: 2026-11-24")
"""
BLENDER_THAT_DRAWS = f"""#!{sys.executable}
import json
import os
import sys
from pathlib import Path

started = {{"arguments": sys.argv[1:], "display": os.environ.get("DISPLAY")}}
Path(__file__).with_name("started").write_text(json.dumps(started))
"""
BLENDER_WITH_NOTHING_TO_DRAW_WITH = f"""#!{sys.executable}
import os

print("Blender VERSION LTS", flush=True)
print("Couldn't open libEGL.so.1: libEGL.so.1: cannot open shared object file", flush=True)
os.abort()
"""
BLENDER_THAT_LEAVES_WITHOUT_A_WORD = "#!/bin/sh\nexit 3\n"
RENDERS_A_FRAME_WITH_EEVEE = """
import sys

import bpy

scene = bpy.context.scene
scene.render.engine = "BLENDER_EEVEE"
scene.render.resolution_x = 32
scene.render.resolution_y = 18
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = sys.argv[-1]
bpy.ops.render.render(write_still=True)
"""
RENDER_SECONDS = 300
DISPLAYS = ("DISPLAY", "WAYLAND_DISPLAY")
BLENDER_WITHOUT_ITS_LIBRARIES = f"""#!{sys.executable}
import sys

print("error while loading shared libraries: libXrender.so.1", file=sys.stderr)
sys.exit(127)
"""
# Stands in for hdiutil of macOS: the image is a tar archive, and attaching it
# unpacks it into the mount point.
HDIUTIL = f"""#!{sys.executable}
import shutil
import sys
import tarfile
from pathlib import Path

record = Path(__file__).with_name("record")
with record.open("a") as file:
    print("hdiutil", *sys.argv[1:], file=file)
if sys.argv[1] == "attach":
    mount_point = Path(sys.argv[sys.argv.index("-mountpoint") + 1])
    if any(mount_point.iterdir()):
        sys.exit("hdiutil: attach failed - mount point is not empty")
    with tarfile.open(sys.argv[-1]) as tar:
        tar.extractall(mount_point, filter="data")
elif sys.argv[1] == "detach":
    for entry in Path(sys.argv[-1]).iterdir():
        shutil.rmtree(entry)
"""
DETACH_FAILS = """elif sys.argv[1] == "detach":
    sys.exit("hdiutil: couldn't unmount: Resource busy")
elif False:"""
DITTO = f"""#!{sys.executable}
import shutil
import sys
from pathlib import Path

record = Path(__file__).with_name("record")
with record.open("a") as file:
    print("ditto", *sys.argv[1:], file=file)
shutil.copytree(sys.argv[1], sys.argv[2], symlinks=True)
"""
DITTO_THAT_FAILS = f"""#!{sys.executable}
import sys

sys.exit("ditto: no space left on device")
"""

MakeArchive = Callable[..., Path]
Bcloud = Callable[..., tuple[int, str, str]]


def build_of(archive: Path, *urls: str, sha256: str | None = None) -> PinnedBlender:
    return PinnedBlender(
        version=VERSION,
        archive=archive.name,
        sha256=sha256 or blender_executable.sha256_of(archive),
        urls=urls or (archive.as_uri(),),
    )


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "source.bin"
    path.write_bytes(b"pinned")
    return path


@pytest.fixture
def make_archive(tmp_path: Path) -> MakeArchive:
    def make(
        name: str, executable: str = "blender", script: str = BLENDER, top: str = FOLDER
    ) -> Path:
        tree = tmp_path / f"tree-{name}"
        path = tree / top / executable
        path.parent.mkdir(parents=True)
        path.write_text(script.replace("VERSION", VERSION))
        path.chmod(0o755)
        archive = tmp_path / name
        with tarfile.open(archive, "w:xz") as tar:
            for entry in sorted(tree.iterdir()):
                tar.add(entry, arcname=entry.name)
        return archive

    return make


@pytest.fixture
def archive(make_archive: MakeArchive) -> Path:
    return make_archive(f"{FOLDER}.tar.xz")


@pytest.fixture
def disk_image(make_archive: MakeArchive) -> Path:
    return make_archive(
        f"{FOLDER}.dmg", executable="Contents/MacOS/Blender", top="Blender.app"
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "data" / "blendercloud" / "blender"


@pytest.fixture
def data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(path))
    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    return path


@pytest.fixture
def mac_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "mac-tools"
    folder.mkdir()
    for name, script in (("hdiutil", HDIUTIL), ("ditto", DITTO)):
        (folder / name).write_text(script)
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(folder))
    return folder


@pytest.fixture
def bcloud(capsys: pytest.CaptureFixture[str]) -> Bcloud:
    def run(*arguments: str) -> tuple[int, str, str]:
        exit_status = main(list(arguments))
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


def pin(monkeypatch: pytest.MonkeyPatch, build: PinnedBlender) -> None:
    monkeypatch.setattr(blender_executable, "pinned_build", lambda: build)


@pytest.mark.parametrize(
    ("platform", "executable"),
    [
        ("linux-x86_64", "blender-5.2.5-linux-x64/blender"),
        (
            "darwin-arm64",
            "blender-5.2.5-macos-arm64/Blender.app/Contents/MacOS/Blender",
        ),
    ],
)
def test_pinned_build_is_the_one_of_this_platform_with_more_than_one_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, executable: str
) -> None:
    monkeypatch.setattr(blender_executable, "this_platform", lambda: platform)

    build = blender_executable.pinned_build()

    assert build == pinned_blenders(platform)[0]
    assert executable_of(build, tmp_path) == tmp_path / executable
    assert len(build.urls) > 1


def test_pinned_build_is_the_first_one_the_lock_has_for_this_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = (
        PinnedBlender(version, f"blender-{version}.tar.xz", WRONG_SHA256, ())
        for version in ("5.2.5", "5.1.0")
    )
    monkeypatch.setattr(
        blender_executable, "pinned_blenders", lambda _: [first, second]
    )

    assert blender_executable.pinned_build() == first


def test_platform_without_a_pinned_build_is_told_to_bring_its_own_blender(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(blender_executable, "this_platform", lambda: "sunos5-sparc")

    with pytest.raises(InstallError) as refused:
        blender_executable.pinned_build()

    assert str(refused.value) == (
        "blendercloud pins no Blender build for sunos5-sparc. Install Blender "
        "5.2.5 yourself and set BLENDERCLOUD_BLENDER to its executable."
    )


def test_blender_is_installed_under_the_data_folder_of_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    named = blender_executable.install_root()
    monkeypatch.setenv("XDG_DATA_HOME", "")
    empty = blender_executable.install_root()
    monkeypatch.delenv("XDG_DATA_HOME")
    unset = blender_executable.install_root()

    assert named == tmp_path / "data" / "blendercloud" / "blender"
    assert empty == tmp_path / "home" / ".local" / "share" / "blendercloud" / "blender"
    assert unset == empty


def test_downloads_trust_the_certificate_authorities_of_certifi(
    tmp_path: Path, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shipped = Path(certifi.where()).read_text().count("BEGIN CERTIFICATE")
    trusted: list[int] = []
    open_address = urllib.request.urlopen

    def recording(url: str, **options: Any) -> Any:
        trusted.append(options["context"].cert_store_stats()["x509_ca"])
        return open_address(url, **options)

    monkeypatch.setattr(urllib.request, "urlopen", recording)

    blender_executable.download(
        [source.as_uri()],
        blender_executable.sha256_of(source),
        tmp_path / "downloaded.bin",
    )

    assert len(trusted) == 1
    assert trusted[0] >= shipped > 0


def test_download_skips_sources_that_fail_or_differ_from_the_pin(
    tmp_path: Path, source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.bin"
    tampered = tmp_path / "tampered.bin"
    tampered.write_bytes(b"tampered")
    destination = tmp_path / "downloaded.bin"

    delivered = blender_executable.download(
        [missing.as_uri(), tampered.as_uri(), source.as_uri()],
        blender_executable.sha256_of(source),
        destination,
    )

    assert delivered == source.as_uri()
    assert destination.read_bytes() == source.read_bytes()
    said = capsys.readouterr().err.splitlines()
    assert said[0] == f"Downloading {missing.as_uri()}"
    assert said[1].startswith(f"Skipping {missing.as_uri()}: ")
    assert said[2:] == [
        f"Downloading {tampered.as_uri()}",
        f"Skipping {tampered.as_uri()}: SHA256 is "
        f"{blender_executable.sha256_of(tampered)}, expected "
        f"{blender_executable.sha256_of(source)}",
        f"Downloading {source.as_uri()}",
    ]


def test_download_keeps_nothing_when_no_source_matches_the_pin(
    tmp_path: Path, source: Path
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    with pytest.raises(InstallError) as failed:
        blender_executable.download(
            [source.as_uri()], WRONG_SHA256, downloads / "downloaded.bin"
        )

    assert str(failed.value) == (
        f"No source delivered downloaded.bin with SHA256 {WRONG_SHA256}. "
        "The lines above say what each one did."
    )
    assert list(downloads.iterdir()) == []


def test_download_that_takes_long_tells_how_far_it_is(
    tmp_path: Path,
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(blender_executable, "PROGRESS_SECONDS", 0)
    monkeypatch.setattr(blender_executable, "CHUNK_BYTES", 2)
    monkeypatch.setattr(blender_executable, "MEGABYTE", 1)

    blender_executable.download(
        [source.as_uri()],
        blender_executable.sha256_of(source),
        tmp_path / "downloaded.bin",
    )

    assert capsys.readouterr().err.splitlines()[1:] == [
        "2 of 6 MB",
        "4 of 6 MB",
        "6 of 6 MB",
    ]


def test_short_download_tells_no_progress(
    tmp_path: Path, source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blender_executable.download(
        [source.as_uri()],
        blender_executable.sha256_of(source),
        tmp_path / "downloaded.bin",
    )

    assert capsys.readouterr().err == f"Downloading {source.as_uri()}\n"


def test_install_unpacks_the_pinned_archive_and_keeps_only_blender(
    archive: Path, root: Path
) -> None:
    installed = blender_executable.install(build_of(archive), root)

    assert installed.blender == root / FOLDER / "blender"
    assert installed.source == archive.as_uri()
    assert installed.blender.read_text().startswith("#!")
    assert [entry.name for entry in root.iterdir()] == [FOLDER]


def test_install_does_nothing_where_the_build_is_installed(
    archive: Path, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = blender_executable.install(build_of(archive), root)
    first.blender.write_text("as it was installed")
    capsys.readouterr()

    second = blender_executable.install(build_of(archive, "file:///nowhere"), root)

    assert second.blender == first.blender
    assert second.source is None
    assert second.blender.read_text() == "as it was installed"
    assert capsys.readouterr().err == ""


def test_install_replaces_a_folder_that_has_lost_its_blender(
    archive: Path, root: Path
) -> None:
    first = blender_executable.install(build_of(archive), root)
    first.blender.unlink()
    (root / FOLDER / "left-over").write_text("")

    second = blender_executable.install(build_of(archive), root)

    assert second.source == archive.as_uri()
    assert [entry.name for entry in (root / FOLDER).iterdir()] == ["blender"]


def test_install_that_another_install_overtakes_uses_what_that_one_installed(
    archive: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unpack_while_another_install_finishes(archive: Path, folder: Path) -> None:
        blender_executable.unpack_tar(archive, folder)
        shutil.copytree(folder, root / FOLDER)
        (root / FOLDER / "blender").write_text("installed by the other one")

    overtaken = Format("blender", unpack_while_another_install_finishes)
    monkeypatch.setitem(blender_executable.FORMATS, ".tar.xz", overtaken)

    installed = blender_executable.install(build_of(archive), root)

    assert installed.blender.read_text() == "installed by the other one"
    assert [entry.name for entry in root.iterdir()] == [FOLDER]


def test_install_leaves_nothing_behind_when_no_source_delivers(
    archive: Path, root: Path
) -> None:
    with pytest.raises(InstallError, match="No source delivered"):
        blender_executable.install(build_of(archive, sha256=WRONG_SHA256), root)

    assert list(root.iterdir()) == []


def test_archive_that_escapes_its_folder_is_not_unpacked(
    tmp_path: Path,
    data_home: Path,
    root: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "outside").write_text("escaped")
    archive = tmp_path / f"{FOLDER}.tar.xz"
    with tarfile.open(archive, "w:xz") as tar:
        tar.add(tmp_path / "outside", arcname="../../outside")
    pin(monkeypatch, build_of(archive))

    exit_status, out, said = bcloud("blender", "install")

    assert (exit_status, out) == (1, "")
    assert said.splitlines()[-1].startswith(
        "bcloud blender install: '../../outside' would be extracted to "
    )
    assert list(root.iterdir()) == []
    assert not (root.parent / "outside").exists()


def test_install_of_a_disk_image_copies_the_app_out_of_the_mounted_image(
    disk_image: Path, root: Path, mac_tools: Path
) -> None:
    installed = blender_executable.install(build_of(disk_image), root)

    staging = "/".join(("STAGING", FOLDER))
    record = re.sub(
        rf"{root}/\.installing-\w+", "STAGING", (mac_tools / "record").read_text()
    )
    assert installed.blender == root / FOLDER / MAC_EXECUTABLE
    assert installed.blender.read_text().startswith("#!")
    assert [entry.name for entry in root.iterdir()] == [FOLDER]
    assert [entry.name for entry in (root / FOLDER).iterdir()] == ["Blender.app"]
    assert record.splitlines() == [
        f"hdiutil attach -nobrowse -readonly -mountpoint STAGING/volume {staging}.dmg",
        f"ditto STAGING/volume/Blender.app {staging}/Blender.app",
        "hdiutil detach -force STAGING/volume",
    ]


def test_disk_image_is_detached_when_the_copy_fails(
    disk_image: Path, root: Path, mac_tools: Path
) -> None:
    (mac_tools / "ditto").write_text(DITTO_THAT_FAILS)

    with pytest.raises(InstallError) as failed:
        blender_executable.install(build_of(disk_image), root)

    record = (mac_tools / "record").read_text().splitlines()
    assert re.fullmatch(
        r"ditto \S+/volume/Blender\.app \S+/Blender\.app exited with status 1:\n"
        r"ditto: no space left on device",
        str(failed.value),
    )
    assert [line.split()[:2] for line in record] == [
        ["hdiutil", "attach"],
        ["hdiutil", "detach"],
    ]
    assert list(root.iterdir()) == []


def test_disk_image_that_does_not_detach_fails_the_install(
    disk_image: Path, root: Path, mac_tools: Path
) -> None:
    (mac_tools / "hdiutil").write_text(
        HDIUTIL.replace('elif sys.argv[1] == "detach":', DETACH_FAILS)
    )

    with pytest.raises(InstallError) as failed:
        blender_executable.install(build_of(disk_image), root)

    assert re.fullmatch(
        r"hdiutil detach -force \S+/volume exited with status 1:\n"
        r"hdiutil: couldn't unmount: Resource busy",
        str(failed.value),
    )
    assert list(root.iterdir()) == []


def test_disk_image_on_a_machine_without_hdiutil_says_so(
    disk_image: Path, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(InstallError, match=r"^hdiutil did not run: "):
        blender_executable.install(build_of(disk_image), root)

    assert list(root.iterdir()) == []


def test_installed_blender_is_the_pinned_build_once_it_is_installed(
    archive: Path, data_home: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin(monkeypatch, build_of(archive))
    before = blender_executable.installed_blender()

    blender_executable.install(build_of(archive), root)

    assert before is None
    assert blender_executable.installed_blender() == root / FOLDER / "blender"


def test_no_blender_is_installed_on_a_platform_without_a_pinned_build(
    data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blender_executable, "this_platform", lambda: "sunos5-sparc")

    assert blender_executable.installed_blender() is None


def test_blender_is_the_named_one_then_the_variable_then_the_installed_then_on_path(
    archive: Path, data_home: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin(monkeypatch, build_of(archive))
    monkeypatch.delenv(BLENDER_VARIABLE, raising=False)
    on_path = chosen_blender()
    blender_executable.install(build_of(archive), root)
    installed = chosen_blender()
    monkeypatch.setenv(BLENDER_VARIABLE, "")
    with_an_empty_variable = chosen_blender()
    monkeypatch.setenv(BLENDER_VARIABLE, "/opt/blender/blender")
    by_variable = chosen_blender()
    named = chosen_blender("/named/blender")

    assert on_path == "blender"
    assert installed == with_an_empty_variable == root / FOLDER / "blender"
    assert by_variable == "/opt/blender/blender"
    assert named == "/named/blender"


@pytest.mark.parametrize("run", ["first", "second"])
def test_command_says_when_the_variable_names_another_blender(
    archive: Path,
    data_home: Path,
    root: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
    run: str,
) -> None:
    pin(monkeypatch, build_of(archive))
    monkeypatch.setenv(BLENDER_VARIABLE, "/opt/blender/blender")
    if run == "second":
        bcloud("blender", "install")

    exit_status, out, said = bcloud("blender", "install")

    assert exit_status == 0
    assert json.loads(out)["blender"] == str(root / FOLDER / "blender")
    assert said.splitlines()[-1] == (
        "BLENDERCLOUD_BLENDER is set to /opt/blender/blender, so bcloud renders "
        "with that one and not with the one installed here."
    )


def test_command_says_nothing_when_the_variable_names_the_installed_blender(
    archive: Path,
    data_home: Path,
    root: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin(monkeypatch, build_of(archive))
    monkeypatch.setenv(BLENDER_VARIABLE, str(root / FOLDER / "blender"))
    bcloud("blender", "install")

    assert bcloud("blender", "install")[2] == ""


def test_command_installs_the_pinned_blender_and_prints_where_it_is(
    archive: Path,
    data_home: Path,
    root: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin(monkeypatch, build_of(archive))

    exit_status, out, said = bcloud("blender", "install")

    assert exit_status == 0
    assert json.loads(out) == {
        "version": VERSION,
        "blender": str(root / FOLDER / "blender"),
        "source": archive.as_uri(),
    }
    assert said == f"Downloading {archive.as_uri()}\nUnpacking {archive.name}\n"


def test_command_run_again_downloads_nothing_and_prints_the_same_blender(
    archive: Path,
    data_home: Path,
    root: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin(monkeypatch, build_of(archive))
    bcloud("blender", "install")
    pin(monkeypatch, build_of(archive, "file:///nowhere"))

    exit_status, out, said = bcloud("blender", "install")

    assert (exit_status, said) == (0, "")
    assert json.loads(out) == {
        "version": VERSION,
        "blender": str(root / FOLDER / "blender"),
        "source": None,
    }


@pytest.mark.parametrize(
    ("script", "said_by_blender"),
    [
        (
            BLENDER_WITHOUT_ITS_LIBRARIES,
            "error while loading shared libraries: libXrender.so.1",
        ),
        (
            BLENDER.replace("VERSION", "4.2.1"),
            "Blender 4.2.1 LTS\n\tbuild date: 2026-11-24",
        ),
        ("Not a program.\n", "[Errno 8] Exec format error: '{blender}'"),
    ],
    ids=["without-its-libraries", "another-version", "not-a-program"],
)
def test_command_exits_1_when_the_installed_blender_does_not_start(
    make_archive: MakeArchive,
    data_home: Path,
    root: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
    script: str,
    said_by_blender: str,
) -> None:
    pin(monkeypatch, build_of(make_archive(f"{FOLDER}.tar.xz", script=script)))
    blender = root / FOLDER / "blender"

    first = bcloud("blender", "install")
    second = bcloud("blender", "install")

    reason = (
        f"bcloud blender install: Blender {VERSION} is in place as {blender}, "
        f"but it does not start:\n{said_by_blender.format(blender=blender)}"
        f"{LIBRARIES if sys.platform == 'linux' else ''}\n"
    )
    assert first[:2] == (1, "")
    assert first[2].endswith(reason)
    assert second == (1, "", reason)


def test_command_exits_1_when_no_source_delivers_the_pinned_archive(
    archive: Path,
    data_home: Path,
    root: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin(monkeypatch, build_of(archive, sha256=WRONG_SHA256))

    exit_status, out, said = bcloud("blender", "install")

    assert (exit_status, out) == (1, "")
    assert said.endswith(
        f"bcloud blender install: No source delivered {archive.name} with SHA256 "
        f"{WRONG_SHA256}. The lines above say what each one did.\n"
    )
    assert blender_executable.installed_blender() is None


def test_command_exits_1_on_a_platform_without_a_pinned_build(
    data_home: Path, bcloud: Bcloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blender_executable, "this_platform", lambda: "sunos5-sparc")

    exit_status, out, said = bcloud("blender", "install")

    assert (exit_status, out) == (1, "")
    assert said.startswith(
        "bcloud blender install: blendercloud pins no Blender build for sunos5-sparc"
    )
    assert not data_home.exists()


def stand_in(folder: Path, script: str) -> Path:
    path = folder / "blender"
    path.write_text(script.replace("VERSION", VERSION))
    path.chmod(0o755)
    return path


def test_blender_that_gets_something_to_draw_with_in_the_background_can_draw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blender = stand_in(tmp_path, BLENDER_THAT_DRAWS)
    monkeypatch.setenv("DISPLAY", ":0")

    as_the_caller = why_it_cannot_draw(blender)
    started_by_the_caller = json.loads(blender.with_name("started").read_text())
    as_a_client = why_it_cannot_draw(blender, {"HOME": str(tmp_path)})
    started_by_a_client = json.loads(blender.with_name("started").read_text())

    assert (as_the_caller, as_a_client) == (None, None)
    assert started_by_the_caller == {
        "arguments": [
            "--background",
            "--python-exit-code",
            "1",
            "--python-expr",
            "import gpu; init = getattr(gpu, 'init', None); init and init()",
        ],
        "display": ":0",
    }
    assert started_by_a_client["display"] is None


def test_blender_that_gets_nothing_to_draw_with_says_why_in_its_last_line(
    tmp_path: Path,
) -> None:
    blender = stand_in(tmp_path, BLENDER_WITH_NOTHING_TO_DRAW_WITH)

    assert why_it_cannot_draw(blender) == (
        "Couldn't open libEGL.so.1: libEGL.so.1: cannot open shared object file"
    )


def test_blender_that_says_nothing_and_one_that_is_not_there_are_named_as_such(
    tmp_path: Path,
) -> None:
    silent = stand_in(tmp_path, BLENDER_THAT_LEAVES_WITHOUT_A_WORD)
    absent = tmp_path / "absent" / "blender"

    assert why_it_cannot_draw(silent) == "Blender exited with status 3"
    assert str(absent) in why_it_cannot_draw(absent)


def test_every_library_named_for_a_machine_is_in_the_worker_image_with_egl() -> None:
    named = LINUX_LIBRARIES.split()

    assert "libegl1" in named
    assert set(named) <= set(BLENDER_LIBRARIES)
    assert named == sorted(named)


@pytest.mark.skipif(
    sys.platform != "linux", reason="Only Linux is asked whether Blender draws."
)
def test_what_the_check_says_is_what_an_eevee_render_without_a_display_does(
    blender: Path, tmp_path: Path
) -> None:
    without_a_display = {
        name: value for name, value in os.environ.items() if name not in DISPLAYS
    }
    image = tmp_path / "frame.png"

    said = why_it_cannot_draw(blender, without_a_display)
    rendered = subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python-expr",
            RENDERS_A_FRAME_WITH_EEVEE,
            "--",
            image,
        ],
        env=without_a_display,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=RENDER_SECONDS,
    )

    assert (said is None, said) == (rendered.returncode == 0, said)
    assert image.is_file() == (said is None)
