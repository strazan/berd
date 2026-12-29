import json
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from modal.exception import AuthError

from berd import job_list, menubar, spend, what_runs
from berd.backends.job_process import RESULT, claim, open_job
from berd.cli import main
from berd.core.job import JobSpec, video_key
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_sign_in import not_signed_in
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.menubar import (
    NO_SWIFTBAR_FOLDER,
    NOT_MACOS,
    TOKEN_NOT_IN_THE_CONFIG,
    MenuBarError,
    install,
    lines,
    plugin_text,
)

BERD = Path("/opt/berd/bin/berd")
NOW = datetime(2026, 12, 29, 15, 30, tzinfo=UTC)
SPEC = JobSpec(
    snapshot_id="3f9a1c0b77e2",
    blender_version="5.2.5",
    frame_start=1,
    frame_end=4,
    frame_rate=24,
)
SAYS_HOW_IT_WAS_CALLED = """#!/bin/sh
printf '%s\\n' "$0" "$@" "storage=${BERD_STORAGE-unset}"
"""
NOTHING_RUNS = {
    "jobs": [],
    "jobs_not_read": [],
    "workstations": [],
    "dollars_per_minute_at_most": 0.0,
    "nothing_runs": True,
}
A_JOB_THAT_RENDERS = {
    "job_id": "bf19bae50247",
    "storage": "modal://berd",
    "state": "rendering",
    "frames_done": 10,
    "frames_total": 48,
    "seconds_left": 61,
    "workers": {"rendering": 3, "asked": 4},
    "gpu": None,
    "max_cost": 1.0,
    "estimated_cost": 0.0421,
    "counted_cost": 0.0831,
    "dollars_per_minute_at_most": 0.0634,
}
A_WORKSTATION = {
    "workstation": "ws-3f9a1c0b",
    "sandbox_id": "sb-Wq1fR7nD3kYt",
    "state": "running",
    "gpu": None,
    "ends_at": "2026-12-29T22:40:00+00:00",
    "dollars_per_hour": 0.38,
    "dollars_per_hour_every_core_busy": 2.65,
    "stop": "berd down --name ws-3f9a1c0b",
}
SOMETHING_RUNS = {
    "jobs": [A_JOB_THAT_RENDERS],
    "jobs_not_read": [],
    "workstations": [A_WORKSTATION],
    "dollars_per_minute_at_most": 0.1076,
    "nothing_runs": False,
}
SPENT = {
    "from": "2026-12-01T00:00:00+00:00",
    "to": "2027-01-01T00:00:00+00:00",
    "billed_by_modal": {
        "read_at": "2026-12-29T15:30:00+00:00",
        "jobs": 11.82,
        "workstations": 2.4,
        "rest_of_the_workspace": 0.39,
        "by_app": {"berd": 11.82, "berd-workstations": 2.4, "another-app": 0.39},
        "by_resource": {"A10": 8.7},
        "by_day": [
            {
                "day": "2026-12-28",
                "jobs": 9.0,
                "workstations": 2.0,
                "rest_of_the_workspace": 0.39,
            },
            {
                "day": "2026-12-29",
                "jobs": 1.23,
                "workstations": 0.4,
                "rest_of_the_workspace": 0.0,
            },
        ],
        "month": {"metered": 14.61, "adjustments": {}, "billed": 14.61},
    },
    "not_billed_why": None,
    "counted_by_berd": {
        "storage": "modal://berd",
        "jobs": 37,
        "cost": 13.05,
        "not_final": 1,
    },
}
NOT_BILLED = SPENT | {
    "billed_by_modal": None,
    "not_billed_why": "Modal did not give the billing | of the workspace.",
    "counted_by_berd": SPENT["counted_by_berd"] | {"jobs": 0, "cost": 0.0},
}
RECENT = {
    "storage": "modal://berd",
    "jobs": [
        {
            "job_id": "bf19bae50247",
            "state": "rendering",
            "frames_done": 10,
            "frames_total": 48,
            "counted_cost": 0.0831,
        },
        {
            "job_id": "0a1b2c3d4e5f",
            "state": "done",
            "frames_done": 48,
            "frames_total": 48,
            "counted_cost": 0.2154,
        },
        {
            "job_id": "99aa88bb77cc",
            "state": "failed",
            "frames_done": 3,
            "frames_total": 48,
            "counted_cost": None,
        },
    ],
    "more": True,
    "unreadable": [],
}
NO_JOBS = {"storage": "modal://berd", "jobs": [], "more": False, "unreadable": []}

Berd = Callable[..., tuple[int, str, str]]


def shown(
    running: Any = NOTHING_RUNS,
    spent: Any = SPENT,
    recent: Any = NO_JOBS,
    berd: Path = BERD,
    storage: str = "modal://berd",
) -> list[str]:
    return lines(running, spent, recent, berd, storage, NOW)


@pytest.fixture
def plugins(tmp_path: Path) -> Path:
    folder = tmp_path / "plugins"
    folder.mkdir()
    return folder


@pytest.fixture
def this_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    berd = tmp_path / "an install" / "bin" / "berd"
    berd.parent.mkdir(parents=True)
    berd.write_text(SAYS_HOW_IT_WAS_CALLED)
    berd.chmod(0o755)
    monkeypatch.setattr(menubar, "berd_of_this_install", lambda: berd)
    monkeypatch.setattr(menubar, "in_the_config", lambda: True)
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    return berd


@pytest.fixture
def berd(capsys: pytest.CaptureFixture[str]) -> Berd:
    def run(*arguments: object) -> tuple[int, str, str]:
        exit_status = main([str(argument) for argument in arguments])
        captured = capsys.readouterr()
        return exit_status, captured.out, captured.err

    return run


def test_install_writes_a_plugin_that_calls_this_berd_for_the_lines_of_the_menu(
    plugins: Path, this_install: Path
) -> None:
    installed = install(plugins)

    plugin = plugins / "berd.1m.sh"
    assert installed == {
        "plugin": str(plugin),
        "calls": str(this_install),
        "every": "1m",
        "storage": None,
        "note": None,
        "remove": f"rm {plugin}",
    }
    assert stat.S_IMODE(plugin.stat().st_mode) == 0o755
    called = subprocess.run(
        [plugin], capture_output=True, text=True, check=True, env={}, timeout=30
    )
    assert called.stdout.splitlines() == [
        str(this_install),
        "menubar",
        "lines",
        "storage=unset",
    ]


@pytest.mark.parametrize(
    ("setting", "written"),
    [
        ("modal://renders", "modal://renders"),
        ("a folder/of renders", "{here}/a folder/of renders"),
        ("it's here", "{here}/it's here"),
    ],
)
def test_plugin_carries_the_storage_setting_of_the_shell_that_installed_it(
    plugins: Path,
    this_install: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    written: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(STORAGE_VARIABLE, setting)

    installed = install(plugins)

    storage = written.format(here=tmp_path)
    assert installed["storage"] == storage
    called = subprocess.run(
        [installed["plugin"]],
        capture_output=True,
        text=True,
        check=True,
        env={},
        cwd=plugins,
        timeout=30,
    )
    assert called.stdout.splitlines()[-1] == f"storage={storage}"


def test_plugin_holds_no_token(
    plugins: Path, this_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-secret-id")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-secret")
    monkeypatch.setattr(menubar, "in_the_config", lambda: False)

    installed = install(plugins)

    written = Path(installed["plugin"]).read_text()
    assert "secret" not in written
    assert written == f"#!/bin/sh\nexec '{this_install}' menubar lines\n"
    assert installed["note"] == TOKEN_NOT_IN_THE_CONFIG


def test_install_replaces_the_plugin_an_earlier_install_wrote(
    plugins: Path, this_install: Path
) -> None:
    install(plugins, every="30s")
    (plugins / "another.1m.sh").write_text("#!/bin/sh\n")

    installed = install(plugins, every="5m")

    assert installed["every"] == "5m"
    assert sorted(path.name for path in plugins.iterdir()) == [
        "another.1m.sh",
        "berd.5m.sh",
    ]


def test_install_takes_the_folder_swiftbar_is_set_to(
    plugins: Path, this_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[list[str]] = []

    def defaults(command: list[str], **settings: Any) -> SimpleNamespace:
        asked.append(command)
        return SimpleNamespace(returncode=0, stdout=f"{plugins}\n")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", defaults)

    installed = install()

    assert installed["plugin"] == str(plugins / "berd.1m.sh")
    assert asked == [["defaults", "read", "com.ameba.SwiftBar", "PluginDirectory"]]


def test_folder_swiftbar_names_from_the_home_folder_is_found(
    this_install: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "plugins of swiftbar").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **settings: SimpleNamespace(
            returncode=0, stdout="~/plugins of swiftbar\n"
        ),
    )

    assert menubar.swiftbar_folder() == tmp_path / "plugins of swiftbar"


def refused(command: list[str], **settings: Any) -> SimpleNamespace:
    return SimpleNamespace(returncode=1, stdout="")


def no_defaults(command: list[str], **settings: Any) -> SimpleNamespace:
    raise FileNotFoundError("defaults")


def never_answers(command: list[str], **settings: Any) -> SimpleNamespace:
    raise subprocess.TimeoutExpired(command, settings["timeout"])


@pytest.mark.parametrize("defaults", [refused, no_defaults, never_answers])
def test_install_without_a_folder_of_swiftbar_says_how_to_get_one(
    this_install: Path,
    monkeypatch: pytest.MonkeyPatch,
    defaults: Callable[..., SimpleNamespace],
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", defaults)

    with pytest.raises(MenuBarError) as told:
        install()

    assert str(told.value) == NO_SWIFTBAR_FOLDER


def test_install_on_another_system_asks_for_the_folder_and_takes_the_one_named(
    plugins: Path, this_install: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    with pytest.raises(MenuBarError) as told:
        install()
    installed = install(plugins)

    assert str(told.value) == NOT_MACOS
    assert Path(installed["plugin"]).is_file()


def test_install_into_what_is_no_folder_writes_nothing(
    this_install: Path, tmp_path: Path
) -> None:
    with pytest.raises(MenuBarError) as told:
        install(tmp_path / "not there")

    assert str(told.value) == (
        f"{tmp_path / 'not there'} is not a folder, so the plugin was not "
        "written. Make the folder, or name the folder of the plugins with --folder."
    )
    assert not (tmp_path / "not there").exists()


def test_plugin_quotes_what_the_shell_would_split() -> None:
    assert plugin_text(Path("/opt/my tools/berd"), "it's here") == (
        "#!/bin/sh\n"
        "BERD_STORAGE='it'\"'\"'s here' exec '/opt/my tools/berd' menubar lines\n"
    )
    assert (
        plugin_text(BERD, None) == "#!/bin/sh\nexec /opt/berd/bin/berd menubar lines\n"
    )


def test_menu_of_a_workspace_where_nothing_runs() -> None:
    assert shown() == [
        "berd",
        "---",
        "Nothing runs on Modal",
        "---",
        "Today: $1.63 billed by Modal",
        "This month: $14.22 billed by Modal",
        "37 jobs ended this month, counted at $13.05 at most",
        "Open Modal's usage page | href=https://modal.com/settings/usage",
        "---",
        "No job in modal://berd",
        "---",
        "Refresh | refresh=true",
    ]


def test_menu_shows_what_runs_with_a_way_to_stop_each_and_all() -> None:
    menu = shown(running=SOMETHING_RUNS)

    assert menu[:9] == [
        "berd 2 · $0.11/min",
        "---",
        "Running on Modal, at most $0.11 a minute",
        "Job bf19bae50247: 10 of 48 frames, about 1 min 1 s left, "
        "$0.08 of $1.00 at most",
        "--Cancel job bf19bae50247 | bash=/opt/berd/bin/berd param1=cancel "
        "param2=bf19bae50247 param3=--storage param4=modal://berd terminal=false "
        "refresh=true",
        "Workstation ws-3f9a1c0b: $0.38 to $2.65 an hour, ends at 22:40 UTC",
        "--Stop workstation ws-3f9a1c0b | bash=/opt/berd/bin/berd param1=down "
        "param2=--name param3=ws-3f9a1c0b terminal=false refresh=true",
        "Stop everything on Modal",
        "--Cancel 1 job and stop 1 workstation | bash=/opt/berd/bin/berd "
        "param1=stop param2=--all terminal=false refresh=true",
    ]
    assert menu[9] == "---"


def test_menu_shows_a_job_in_another_state_a_job_not_read_and_other_workstations() -> (
    None
):
    running = {
        "jobs": [
            A_JOB_THAT_RENDERS
            | {"state": "stitching", "seconds_left": 4, "counted_cost": None},
            A_JOB_THAT_RENDERS | {"job_id": "0a1b2c3d4e5f", "seconds_left": None},
        ],
        "jobs_not_read": [
            {"job_id": "77e2ab015c07", "storage": "modal://gone", "why": "No | answer"}
        ],
        "workstations": [
            A_WORKSTATION | {"gpu": "RTX-PRO-6000", "dollars_per_hour": 3.46},
            A_WORKSTATION | {"workstation": None, "stop": None},
            A_WORKSTATION | {"state": "starting", "workstation": None},
            A_WORKSTATION | {"dollars_per_hour": None},
        ],
        "dollars_per_minute_at_most": 0.4,
        "nothing_runs": False,
    }

    menu = shown(running=running)

    assert menu[0] == "berd 7 · $0.40/min"
    said = [line for line in menu[2:] if not line.startswith("--")]
    assert said[:8] == [
        "Running on Modal, at most $0.40 a minute",
        "Job bf19bae50247: stitching",
        "Job 0a1b2c3d4e5f: 10 of 48 frames, $0.08 of $1.00 at most",
        "Job 77e2ab015c07 could not be read",
        "Workstation ws-3f9a1c0b: $3.46 to $2.65 an hour, with an RTX-PRO-6000, "
        "ends at 22:40 UTC",
        "Workstation sb-Wq1fR7nD3kYt: $0.38 to $2.65 an hour, ends at 22:40 UTC",
        "A workstation is starting",
        "Workstation ws-3f9a1c0b: ends at 22:40 UTC",
    ]
    assert "--No / answer" in menu
    stops = [line for line in menu if line.startswith("--Stop workstation")]
    assert len(stops) == 2
    assert [line for line in menu if line.startswith("--Cancel 3 jobs and stop 4")]


def test_menu_shows_the_last_jobs_with_a_way_to_the_video_of_one_that_is_done() -> None:
    menu = shown(recent=RECENT, storage="/renders of/the studio")

    start = menu.index("Last jobs")
    assert menu[start : start + 6] == [
        "Last jobs",
        "bf19bae50247: rendering, 10 of 48 frames, $0.08 at most",
        "0a1b2c3d4e5f: done, $0.22 at most",
        "--Open the video | bash=/opt/berd/bin/berd param1=menubar param2=open "
        'param3=0a1b2c3d4e5f param4=--storage param5="/renders of/the studio" '
        "terminal=false",
        "99aa88bb77cc: failed, 3 of 48 frames",
        "---",
    ]


def test_menu_without_the_bill_says_why_in_a_line_of_its_own() -> None:
    menu = shown(spent=NOT_BILLED)

    assert menu[4:7] == [
        "Modal's bill could not be read",
        "--Modal did not give the billing / of the workspace.",
        "Open Modal's usage page | href=https://modal.com/settings/usage",
    ]


def test_menu_whose_parts_could_not_be_read_says_so_for_each_and_stays() -> None:
    menu = shown(running="No Modal token\nwas found.", spent="Gone", recent="Full")

    assert menu == [
        "berd ?",
        "---",
        "What runs on Modal could not be read",
        "--No Modal token was found.",
        "---",
        "What was spent could not be read",
        "--Gone",
        "---",
        "The jobs could not be read",
        "--Full",
        "---",
        "Refresh | refresh=true",
    ]


def test_path_of_berd_with_a_space_is_one_value_in_the_menu() -> None:
    menu = shown(running=SOMETHING_RUNS, berd=Path("/opt/my tools/berd"))

    assert 'bash="/opt/my tools/berd" param1=stop param2=--all' in menu[8]


def test_every_line_of_the_menu_is_one_line_with_one_bar_at_the_most() -> None:
    menu = shown(running=SOMETHING_RUNS, spent=NOT_BILLED, recent=RECENT)

    assert all("\n" not in line and line.count("|") <= 1 for line in menu)
    assert all(line.strip() for line in menu)


def test_berd_menubar_lines_prints_what_the_commands_tell(
    berd: Berd,
    this_install: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    job_id = open_job(storage, SPEC)
    asked: list[Any] = []

    def spent(of: Any, period: str, now: datetime) -> dict[str, Any]:
        asked.append((str(of.root), period))
        return SPENT

    monkeypatch.setattr(what_runs, "what_runs", lambda: NOTHING_RUNS)
    monkeypatch.setattr(spend, "spend", spent)

    exit_status, out, error = berd("menubar", "lines", "--storage", storage.root)

    assert (exit_status, error) == (0, "")
    printed = out.splitlines()
    assert printed[:3] == ["berd", "---", "Nothing runs on Modal"]
    assert f"{job_id}: rendering, 0 of 4 frames" in printed
    assert asked == [(str(storage.root), "this-month")]


def test_berd_menubar_lines_stays_a_menu_when_modal_refuses_the_token(
    berd: Berd, this_install: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = AuthError("Token missing.")

    def refused_by_modal(*arguments: Any) -> dict[str, Any]:
        raise refusal

    monkeypatch.setattr(what_runs, "what_runs", refused_by_modal)
    monkeypatch.setattr(spend, "spend", refused_by_modal)
    monkeypatch.setattr(job_list, "jobs", refused_by_modal)

    exit_status, out, error = berd("menubar", "lines", "--storage", tmp_path)

    why = " ".join(not_signed_in(refusal).split()).replace("|", "/")
    assert (exit_status, error) == (0, "")
    assert out.splitlines() == [
        "berd ?",
        "---",
        "What runs on Modal could not be read",
        f"--{why}",
        "---",
        "What was spent could not be read",
        f"--{why}",
        "---",
        "The jobs could not be read",
        f"--{why}",
        "---",
        "Refresh | refresh=true",
    ]


def test_berd_menubar_lines_stays_a_menu_when_a_part_fails_in_a_way_nobody_foresaw(
    berd: Berd, this_install: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> dict[str, Any]:
        raise KeyError("dollars_per_minute_at_most")

    monkeypatch.setattr(what_runs, "what_runs", broken)
    monkeypatch.setattr(spend, "spend", lambda *arguments: SPENT)

    exit_status, out, error = berd("menubar", "lines", "--storage", tmp_path)

    assert (exit_status, error) == (0, "")
    assert out.splitlines()[:4] == [
        "berd ?",
        "---",
        "What runs on Modal could not be read",
        "--'dollars_per_minute_at_most'",
    ]
    assert "This month: $14.22 billed by Modal" in out.splitlines()


def test_berd_menubar_lines_without_a_berd_to_call_is_a_menu_that_says_so(
    berd: Berd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_found() -> Path:
        raise MenuBarError("The command berd was not found.")

    monkeypatch.setattr(menubar, "berd_of_this_install", not_found)

    exit_status, out, error = berd("menubar", "lines", "--storage", tmp_path)

    assert (exit_status, error) == (0, "")
    assert out.splitlines() == [
        "berd ?",
        "---",
        "The menu could not be read",
        "--The command berd was not found.",
    ]


def test_berd_of_this_install_is_the_one_beside_the_python_that_runs_it() -> None:
    assert menubar.berd_of_this_install() == Path(sys.executable).with_name("berd")


def test_berd_menubar_install_prints_what_it_wrote(
    berd: Berd, plugins: Path, this_install: Path
) -> None:
    exit_status, out, error = berd(
        "menubar", "install", "--folder", plugins, "--every", "30s"
    )

    assert (exit_status, error) == (0, "")
    assert json.loads(out)["plugin"] == str(plugins / "berd.30s.sh")
    assert os.access(plugins / "berd.30s.sh", os.X_OK)


def test_berd_menubar_install_that_cannot_write_says_why_and_exits_1(
    berd: Berd, this_install: Path, tmp_path: Path
) -> None:
    exit_status, out, error = berd("menubar", "install", "--folder", tmp_path / "none")

    assert (exit_status, out) == (1, "")
    assert error.startswith(
        f"berd menubar install: {tmp_path / 'none'} is not a folder"
    )


def test_berd_menubar_open_opens_the_video_of_a_job_that_is_done(
    berd: Berd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    job_id = open_job(storage, SPEC)
    assert claim(storage, job_id, RESULT)
    storage.put(video_key(job_id), b"the video")
    opened: list[str] = []
    monkeypatch.setattr(menubar.webbrowser, "open", opened.append)

    exit_status, out, error = berd("menubar", "open", job_id, "--storage", storage.root)

    assert (exit_status, error) == (0, "")
    link = (storage.root / video_key(job_id)).as_uri()
    assert json.loads(out) == {"job_id": job_id, "opened": link}
    assert opened == [link]


def test_berd_menubar_open_of_a_job_without_a_video_opens_nothing_and_says_why(
    berd: Berd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    job_id = open_job(storage, SPEC)
    opened: list[str] = []
    monkeypatch.setattr(menubar.webbrowser, "open", opened.append)

    exit_status, out, error = berd("menubar", "open", job_id, "--storage", storage.root)

    assert (exit_status, out) == (1, "")
    assert error == (
        f"berd menubar open: Job {job_id} has no video: it is rendering, 0 of 4 "
        "frames are done.\n"
    )
    assert opened == []
