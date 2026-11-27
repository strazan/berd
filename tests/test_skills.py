import io
import json
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from blendercloud import ai_clients, skills
from blendercloud.cli import main

AGENT_DIR = Path(__file__).resolve().parent.parent / "src" / "blendercloud" / "agent"
REPOSITORY = Path(__file__).resolve().parent.parent
SKILLS = ["fast-preview", "render-flow"]
RULE = "fast-preview"
NOT_FOR_CLAUDE_CODE = (
    "Skipped Claude Code: no claude on PATH and no folder {home}/.claude\n"
)
RULE_NEEDS_A_PROJECT = (
    "Cursor reads rules from a project folder only. "
    "For the fast-preview rule in a project: bcloud skills --project FOLDER\n"
)
UPLOAD = (
    "Claude Desktop reads no folder. "
    "Upload the zip files in {home}/blendercloud-skills under Customize, Skills.\n"
)
NO_CLAUDE_DESKTOP = (
    "No Claude Desktop was found on this machine: the zip files in "
    "{home}/blendercloud-skills are for one that is installed later.\n"
)
KEPT_ONE = (
    "bcloud skills: 1 file was kept, because bcloud did not write what is in there "
    "now. --force replaces what was kept.\n"
)
KEPT_FOUR = KEPT_ONE.replace("1 file was", "4 files were")
NOTES_OF_A_DESIGNER = b"\nIn this studio, always render at 4K.\n"
BUILD_SECONDS = 120

Bcloud = Callable[..., tuple[int, str, str]]


def shipped(name: str) -> bytes:
    return (AGENT_DIR / name).read_bytes()


def skill_files(home: Path, client: str) -> list[Path]:
    return [home / client / "skills" / skill / "SKILL.md" for skill in SKILLS]


def zip_files(home: Path) -> list[Path]:
    return [home / "blendercloud-skills" / f"{skill}.zip" for skill in SKILLS]


def record(home: Path) -> Path:
    return home / ".config" / "blendercloud" / "skills.json"


def lines(outcome: str, *paths: Path) -> str:
    return "".join(f"{outcome} {path}\n" for path in paths)


def tree(folder: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path.relative_to(folder)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "tools").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "tools"))
    monkeypatch.setattr(ai_clients, "MAC_APP_FOLDERS", (Path("~/Applications"),))
    return home


@pytest.fixture
def bcloud(capsys: pytest.CaptureFixture[str]) -> Bcloud:
    def run(*arguments: object) -> tuple[int, str, str]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


@pytest.fixture
def earlier_version(tmp_path: Path) -> Path:
    earlier = tmp_path / "earlier-version"
    shutil.copytree(AGENT_DIR, earlier)
    for path in earlier.rglob("*.md*"):
        path.write_bytes(path.read_bytes() + b"\nA line of an earlier version.\n")
    return earlier


def test_skills_go_to_cursor_as_folders_and_to_claude_desktop_as_zip_files(
    home: Path, bcloud: Bcloud
) -> None:
    exit_status, out, err = bcloud("skills")

    cursor, zips = skill_files(home, ".cursor"), zip_files(home)
    assert (exit_status, err) == (0, "")
    assert out == (
        lines("Wrote", *cursor, *zips, record(home))
        + NOT_FOR_CLAUDE_CODE.format(home=home)
        + RULE_NEEDS_A_PROJECT
        + NO_CLAUDE_DESKTOP.format(home=home)
    )
    for skill, folder, archive in zip(SKILLS, cursor, zips, strict=True):
        assert folder.read_bytes() == shipped(f"{skill}/SKILL.md")
        with zipfile.ZipFile(archive) as unpacked:
            assert unpacked.namelist() == [f"{skill}/SKILL.md"]
            assert unpacked.read(f"{skill}/SKILL.md") == shipped(f"{skill}/SKILL.md")
    assert sorted(tree(home)) == sorted(
        str(path.relative_to(home)) for path in (*cursor, *zips, record(home))
    )


def settings_of_claude_desktop(home: Path, platform: str) -> None:
    folder = ai_clients.claude_desktop_config(home, platform).parent
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}")


def claude_app(home: Path, platform: str) -> None:
    (home / "Applications" / "Claude.app").mkdir(parents=True)


def entry_that_bcloud_setup_wrote(home: Path, platform: str) -> None:
    config = ai_clients.claude_desktop_config(home, platform)
    config.parent.mkdir(parents=True)
    config.write_text('{"mcpServers": {}}')
    ai_clients.backed_up(config)


@pytest.mark.parametrize(
    ("there", "platform"),
    [
        (settings_of_claude_desktop, "linux"),
        (settings_of_claude_desktop, "darwin"),
        (claude_app, "darwin"),
    ],
)
def test_machine_with_claude_desktop_is_told_to_upload_the_zip_files(
    home: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
    there: Callable[[Path, str], None],
    platform: str,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    there(home, platform)

    exit_status, out, err = bcloud("skills")

    assert (exit_status, err) == (0, "")
    assert out.endswith(RULE_NEEDS_A_PROJECT + UPLOAD.format(home=home))
    assert "No Claude Desktop" not in out


@pytest.mark.parametrize(
    ("there", "platform"),
    [
        (entry_that_bcloud_setup_wrote, "linux"),
        (entry_that_bcloud_setup_wrote, "darwin"),
        (claude_app, "linux"),
    ],
)
def test_machine_without_claude_desktop_is_not_told_to_upload_anything(
    home: Path,
    bcloud: Bcloud,
    monkeypatch: pytest.MonkeyPatch,
    there: Callable[[Path, str], None],
    platform: str,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    there(home, platform)

    exit_status, out, err = bcloud("skills")

    assert (exit_status, err) == (0, "")
    assert out.endswith(RULE_NEEDS_A_PROJECT + NO_CLAUDE_DESKTOP.format(home=home))
    assert "Upload" not in out
    assert zip_files(home)[0].is_file()


@pytest.mark.parametrize(
    "there", [None, settings_of_claude_desktop, entry_that_bcloud_setup_wrote]
)
def test_bcloud_skills_finds_claude_desktop_where_bcloud_setup_does(
    home: Path,
    bcloud: Bcloud,
    there: Callable[[Path, str], None] | None,
) -> None:
    if there:
        there(home, sys.platform)
    found_by_setup = ai_clients.has_claude_desktop(home, sys.platform)

    _, out, _ = bcloud("skills")

    assert ("Upload the zip files" in out) == found_by_setup
    assert ("No Claude Desktop was found" in out) != found_by_setup


def test_every_skill_folder_of_the_package_is_installed(
    home: Path, bcloud: Bcloud
) -> None:
    bcloud("skills")

    installed = sorted(path.name for path in (home / ".cursor" / "skills").iterdir())
    assert installed == sorted(
        path.parent.name for path in AGENT_DIR.glob("*/SKILL.md")
    )
    assert installed == SKILLS


@pytest.mark.parametrize("sign", ["claude on PATH", "a .claude folder"])
def test_claude_code_gets_the_skills_and_the_rule_when_it_is_on_the_machine(
    home: Path, bcloud: Bcloud, tmp_path: Path, sign: str
) -> None:
    if sign == "claude on PATH":
        claude = tmp_path / "tools" / "claude"
        claude.write_text("#!/bin/sh\n")
        claude.chmod(0o755)
    else:
        (home / ".claude").mkdir()

    exit_status, out, err = bcloud("skills")

    claude_code = skill_files(home, ".claude")
    rule = home / ".claude" / "rules" / f"{RULE}.md"
    assert (exit_status, err) == (0, "")
    assert out == (
        lines(
            "Wrote",
            *skill_files(home, ".cursor"),
            *claude_code,
            rule,
            *zip_files(home),
            record(home),
        )
        + RULE_NEEDS_A_PROJECT
        + NO_CLAUDE_DESKTOP.format(home=home)
    )
    assert rule.read_bytes() == shipped(f"{RULE}.md")
    for skill, folder in zip(SKILLS, claude_code, strict=True):
        assert folder.read_bytes() == shipped(f"{skill}/SKILL.md")


def test_project_gets_the_rule_as_a_cursor_rule(
    home: Path, bcloud: Bcloud, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for project in ("launch", "teaser"):
        (tmp_path / "scenes" / project).mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "scenes")

    exit_status, out, _ = bcloud(
        "skills", "--project", "launch", "--project", tmp_path / "scenes" / "teaser"
    )

    rules = [
        tmp_path / "scenes" / project / ".cursor" / "rules" / f"{RULE}.mdc"
        for project in ("launch", "teaser")
    ]
    assert exit_status == 0
    assert lines("Wrote", *rules) in out
    assert RULE_NEEDS_A_PROJECT not in out
    assert [rule.read_bytes() for rule in rules] == [shipped(f"{RULE}.mdc")] * 2
    assert not (home / ".cursor" / "rules").exists()


def test_second_run_changes_no_file(home: Path, bcloud: Bcloud, tmp_path: Path) -> None:
    (home / ".claude").mkdir()
    (tmp_path / "launch").mkdir()
    bcloud("skills", "--project", tmp_path / "launch")
    after_first_run = tree(tmp_path)

    exit_status, out, err = bcloud("skills", "--project", tmp_path / "launch")

    assert (exit_status, err) == (0, "")
    assert tree(tmp_path) == after_first_run
    assert out == (
        lines(
            "Unchanged",
            *skill_files(home, ".cursor"),
            *skill_files(home, ".claude"),
            home / ".claude" / "rules" / f"{RULE}.md",
            tmp_path / "launch" / ".cursor" / "rules" / f"{RULE}.mdc",
            *zip_files(home),
            record(home),
        )
        + NO_CLAUDE_DESKTOP.format(home=home)
    )


def test_file_the_designer_changed_is_kept_until_the_designer_says_to_replace_it(
    home: Path, bcloud: Bcloud
) -> None:
    fast_preview, render_flow = skill_files(home, ".cursor")
    bcloud("skills")
    render_flow.write_bytes(render_flow.read_bytes() + NOTES_OF_A_DESIGNER)
    changed = tree(home)

    kept = bcloud("skills")
    after_kept = tree(home)
    replaced = bcloud("skills", "--force")
    afterwards = bcloud("skills")

    assert kept[0] == 1
    assert kept[1].startswith(
        lines("Unchanged", fast_preview) + lines("Kept", render_flow)
    )
    assert kept[2] == KEPT_ONE
    assert after_kept == changed
    assert (replaced[0], replaced[2]) == (0, "")
    assert lines("Replaced", render_flow) in replaced[1]
    assert render_flow.read_bytes() == shipped("render-flow/SKILL.md")
    assert (afterwards[0], afterwards[2]) == (0, "")
    assert lines("Unchanged", fast_preview, render_flow) in afterwards[1]


def test_file_that_bcloud_did_not_write_is_kept_and_the_others_are_installed(
    home: Path, bcloud: Bcloud
) -> None:
    fast_preview, render_flow = skill_files(home, ".cursor")
    fast_preview.parent.mkdir(parents=True)
    fast_preview.write_text("A skill of the designer's own with the same name.\n")
    render_flow.parent.mkdir(parents=True)
    render_flow.write_bytes(shipped("render-flow/SKILL.md"))

    exit_status, out, err = bcloud("skills")

    assert (exit_status, err) == (1, KEPT_ONE)
    assert out.startswith(
        lines("Kept", fast_preview)
        + lines("Unchanged", render_flow)
        + lines("Wrote", *zip_files(home), record(home))
    )
    assert fast_preview.read_text() == (
        "A skill of the designer's own with the same name.\n"
    )
    assert str(fast_preview) not in json.loads(record(home).read_text())


def test_file_bcloud_wrote_is_updated_when_bcloud_ships_a_new_version(
    home: Path, bcloud: Bcloud, earlier_version: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (home / ".claude").mkdir()
    every_file = [
        *skill_files(home, ".cursor"),
        *skill_files(home, ".claude"),
        home / ".claude" / "rules" / f"{RULE}.md",
        *zip_files(home),
        record(home),
    ]
    with monkeypatch.context() as patch:
        patch.setattr(skills, "shipped", lambda: earlier_version)
        bcloud("skills")
    earlier = (home / ".cursor" / "skills" / "render-flow" / "SKILL.md").read_bytes()
    (home / ".claude" / "rules" / f"{RULE}.md").chmod(0o600)

    exit_status, out, err = bcloud("skills")

    assert earlier == shipped("render-flow/SKILL.md") + (
        b"\nA line of an earlier version.\n"
    )
    assert (exit_status, err) == (0, "")
    assert out.startswith(lines("Updated", *every_file))
    for client in (".cursor", ".claude"):
        for skill, path in zip(SKILLS, skill_files(home, client), strict=True):
            assert path.read_bytes() == shipped(f"{skill}/SKILL.md")
    rule = home / ".claude" / "rules" / f"{RULE}.md"
    assert rule.read_bytes() == shipped(f"{RULE}.md")
    assert rule.stat().st_mode & 0o777 == 0o600
    with zipfile.ZipFile(zip_files(home)[1]) as unpacked:
        assert unpacked.read("render-flow/SKILL.md") == shipped("render-flow/SKILL.md")


def test_change_of_the_designer_survives_a_new_version_of_bcloud(
    home: Path, bcloud: Bcloud, earlier_version: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fast_preview, render_flow = skill_files(home, ".cursor")
    with monkeypatch.context() as patch:
        patch.setattr(skills, "shipped", lambda: earlier_version)
        bcloud("skills")
    render_flow.write_bytes(render_flow.read_bytes() + NOTES_OF_A_DESIGNER)

    exit_status, out, err = bcloud("skills")

    assert (exit_status, err) == (1, KEPT_ONE)
    assert out.startswith(lines("Updated", fast_preview) + lines("Kept", render_flow))
    assert render_flow.read_bytes().endswith(NOTES_OF_A_DESIGNER)


def test_file_that_was_copied_by_hand_is_taken_over_when_it_is_the_shipped_one(
    home: Path, bcloud: Bcloud, earlier_version: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    render_flow = skill_files(home, ".cursor")[1]
    render_flow.parent.mkdir(parents=True)
    shutil.copy(earlier_version / "render-flow" / "SKILL.md", render_flow)
    with monkeypatch.context() as patch:
        patch.setattr(skills, "shipped", lambda: earlier_version)
        _, by_hand, _ = bcloud("skills")

    exit_status, out, _ = bcloud("skills")

    assert lines("Unchanged", render_flow) in by_hand
    assert exit_status == 0
    assert lines("Updated", render_flow) in out


def test_zip_file_is_the_same_whenever_and_wherever_it_is_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contents = {"SKILL.md": b"A skill.\n", "scripts/check.py": b"print()\n"}

    archive = skills.zipped("a-skill", contents)
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "win32")
        on_windows = skills.zipped("a-skill", contents)

    assert archive == skills.zipped("a-skill", dict(reversed(contents.items())))
    assert archive == on_windows
    with zipfile.ZipFile(io.BytesIO(archive)) as unpacked:
        assert unpacked.namelist() == ["a-skill/SKILL.md", "a-skill/scripts/check.py"]
        assert {
            (entry.date_time, entry.create_system, entry.external_attr >> 16)
            for entry in unpacked.infolist()
        } == {((1980, 1, 1, 0, 0, 0), 3, 0o100644)}
        assert unpacked.read("a-skill/scripts/check.py") == b"print()\n"


def test_skill_with_more_files_than_one_is_installed_whole(
    home: Path, bcloud: Bcloud, earlier_version: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (earlier_version / "render-flow" / "scripts").mkdir()
    (earlier_version / "render-flow" / "scripts" / "wait.py").write_text("print()\n")
    (earlier_version / "render-flow" / ".DS_Store").write_bytes(b"\0")
    (earlier_version / "notes").mkdir()
    (earlier_version / "notes" / "TODO.md").write_text("No skill.\n")
    monkeypatch.setattr(skills, "shipped", lambda: earlier_version)

    bcloud("skills")

    installed = home / ".cursor" / "skills" / "render-flow"
    assert sorted(path.name for path in installed.parent.iterdir()) == SKILLS
    assert sorted(
        str(path.relative_to(installed)) for path in installed.rglob("*")
    ) == [
        "SKILL.md",
        "scripts",
        "scripts/wait.py",
    ]
    with zipfile.ZipFile(zip_files(home)[1]) as unpacked:
        assert unpacked.namelist() == [
            "render-flow/SKILL.md",
            "render-flow/scripts/wait.py",
        ]


def test_file_behind_a_link_is_replaced_and_the_link_stays(
    home: Path, bcloud: Bcloud, tmp_path: Path
) -> None:
    render_flow = skill_files(home, ".cursor")[1]
    kept_elsewhere = tmp_path / "dotfiles" / "render-flow.md"
    kept_elsewhere.parent.mkdir()
    kept_elsewhere.write_text("An earlier text.\n")
    render_flow.parent.mkdir(parents=True)
    render_flow.symlink_to(kept_elsewhere)

    exit_status, out, _ = bcloud("skills", "--force")

    assert exit_status == 0
    assert lines("Replaced", render_flow) in out
    assert render_flow.is_symlink()
    assert kept_elsewhere.read_bytes() == shipped("render-flow/SKILL.md")


def test_nothing_is_written_when_a_file_cannot_be_read(
    home: Path, bcloud: Bcloud
) -> None:
    skill_files(home, ".cursor")[1].mkdir(parents=True)

    exit_status, out, err = bcloud("skills")

    assert (exit_status, out) == (1, "")
    assert err.startswith("bcloud skills: ")
    assert str(skill_files(home, ".cursor")[1]) in err
    assert tree(home) == {}


@pytest.mark.parametrize("damaged", ["not the record", "[]", '{"a file": 5}'])
def test_record_that_cannot_be_read_makes_bcloud_keep_what_differs(
    home: Path,
    bcloud: Bcloud,
    earlier_version: Path,
    monkeypatch: pytest.MonkeyPatch,
    damaged: str,
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(skills, "shipped", lambda: earlier_version)
        bcloud("skills")
    record(home).write_text(damaged)

    exit_status, out, err = bcloud("skills")

    assert (exit_status, err) == (1, KEPT_FOUR)
    assert out.startswith(
        lines("Kept", *skill_files(home, ".cursor"), *zip_files(home))
    )
    assert lines("Updated", record(home)) in out
    assert json.loads(record(home).read_text()) == {}


def test_project_that_is_not_a_folder_exits_2(
    home: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["skills", "--project", str(tmp_path / "nowhere")])

    assert exit_.value.code == 2
    assert f"there is no folder at {tmp_path / 'nowhere'}" in capsys.readouterr().err
    assert tree(home) == {}


def test_package_that_is_built_holds_the_rule_and_the_skills(
    uv: str, tmp_path: Path
) -> None:
    subprocess.run(
        [uv, "build", "--out-dir", tmp_path, REPOSITORY],
        check=True,
        capture_output=True,
        timeout=BUILD_SECONDS,
    )

    [wheel] = tmp_path.glob("*.whl")
    with zipfile.ZipFile(wheel) as built:
        packed = {
            name.removeprefix("blendercloud/agent/"): built.read(name)
            for name in built.namelist()
            if name.startswith("blendercloud/agent/") and not name.endswith("/")
        }
    assert packed == {
        str(path.relative_to(AGENT_DIR)): path.read_bytes()
        for path in AGENT_DIR.rglob("*")
        if path.is_file()
    }
    assert set(packed) >= {
        f"{RULE}.md",
        f"{RULE}.mdc",
        *(f"{skill}/SKILL.md" for skill in SKILLS),
    }
