import re
import subprocess
import tarfile
from importlib.metadata import version
from pathlib import Path

import pytest

from berd.cli import command_line
from berd.core.blender_lock import pinned_version

REPOSITORY = Path(__file__).resolve().parent.parent
README = REPOSITORY / "README.md"
GUIDE = REPOSITORY / "GUIDE.md"
LINK = re.compile(r"\]\(([^)]+)\)")
COMMAND_ROW = re.compile(r"^\| `berd ([\w ]+)` \| .+ \|$", re.MULTILINE)
PLACEHOLDER = re.compile(r"<[^>]+>")
MOST_LINES = 100
BUILD_SECONDS = 120


def test_readme_is_one_screen() -> None:
    assert len(README.read_text().splitlines()) <= MOST_LINES


def test_readme_gives_the_install_line_of_the_released_package() -> None:
    readme = README.read_text()

    assert "\nuv tool install --python 3.13 berd\n" in readme
    assert "not published" not in readme
    assert "git+https" not in readme


def test_readme_has_no_link_that_is_dead_on_pypi() -> None:
    targets = LINK.findall(README.read_text())

    assert targets
    assert [target for target in targets if not target.startswith("https://")] == []


def test_readme_says_where_the_guide_is_without_a_link_to_it() -> None:
    readme = README.read_text()

    assert "`GUIDE.md`" in readme
    assert "in the source archive of `berd`" in readme


def test_readme_names_the_blender_berd_is_pinned_to() -> None:
    assert f"**Blender {pinned_version()},**" in README.read_text()


def test_every_command_in_the_table_of_the_readme_is_a_command_of_berd(
    capsys: pytest.CaptureFixture[str],
) -> None:
    commands = COMMAND_ROW.findall(README.read_text())

    assert len(commands) >= 10
    for command in commands:
        with pytest.raises(SystemExit) as exit_:
            command_line().parse_args([*command.split(), "--help"])
        assert exit_.value.code == 0
        assert capsys.readouterr().out.startswith(f"usage: berd {command}")


def test_every_command_of_the_job_in_the_readme_parses() -> None:
    job = README.read_text().split("## One job\n")[1].split("```")[1]
    lines = [
        PLACEHOLDER.sub("0123456789ab", line).split()[1:]
        for line in job.splitlines()
        if line.startswith("berd ")
    ]

    assert [line[0] for line in lines] == ["snapshot", "submit", "status", "video"]
    for line in lines:
        command_line().parse_args(line)


def test_source_archive_holds_the_guide(uv: str, tmp_path: Path) -> None:
    subprocess.run(
        [uv, "build", "--sdist", "--out-dir", tmp_path, REPOSITORY],
        check=True,
        capture_output=True,
        timeout=BUILD_SECONDS,
    )
    [source] = tmp_path.glob("*.tar.gz")

    with tarfile.open(source) as archive:
        guide = archive.extractfile(f"berd-{version('berd')}/GUIDE.md").read()

    assert guide == GUIDE.read_bytes()
