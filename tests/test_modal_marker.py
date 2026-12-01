import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import modal
import pytest

from berd.backends.modal_expiry import STORAGES, storages_named
from berd.backends.modal_sweep import REGISTER, register_named

REPOSITORY = Path(__file__).resolve().parent.parent
THIS_FILE = Path(__file__).relative_to(REPOSITORY).as_posix()
SIGNS_IN = f"{THIS_FILE}::test_modal_token_of_the_environment_signs_in"
SEES_NO_TOKEN = f"{THIS_FILE}::test_test_without_the_marker_sees_no_modal_token"
TOKEN_VARIABLES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
TAKES_TOO_LONG = f"{THIS_FILE}::test_modal_test_takes_as_long_as_it_is_told_to"
SETUP_TAKES_TOO_LONG = f"{THIS_FILE}::test_setup_of_a_modal_test_takes_as_long_as_told"
NOT_RUN = "NOT RUN: 1 test that needs Modal"
NEED_MODAL = [
    "test_modal_token_of_the_environment_signs_in",
    "test_modal_test_takes_as_long_as_it_is_told_to",
    "test_setup_of_a_modal_test_takes_as_long_as_told",
    "test_modal_test_writes_into_the_registers_it_opens_by_their_names",
    "test_registers_of_a_modal_test_are_its_own_and_are_gone_after_it_although_it_failed",
]
RAN_IN = re.compile(r"^\[(gw\d+)\] .* PASSED .*::(\w+)", re.MULTILINE)
ONE_PROCESS = (
    "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are set: the tests run in one process, "
    "one after another, so the tests that need Modal do"
)
PYTEST_SECONDS = 120
SECONDS_TO_TAKE_VARIABLE = "BERD_TEST_SECONDS_TO_TAKE"
LEFT_BEHIND_VARIABLE = "BERD_TEST_LEFT_BEHIND"
ANY_TOKEN = {"MODAL_TOKEN_ID": "ak-any", "MODAL_TOKEN_SECRET": "as-any"}
WRITES_INTO_THE_REGISTERS = (
    f"{THIS_FILE}::test_modal_test_writes_into_the_registers_it_opens_by_their_names"
)
OPENED_VARIABLE = "BERD_TEST_OPENED_REGISTERS"
TEST_NAME = "berd-test-"
NOT_OUTCOMES = ("warning", "warnings", "deselected")


def run_pytest(
    test: str, *options: str, processes: int = 0, **variables: str
) -> tuple[int, str]:
    kept = {
        name: value
        for name, value in os.environ.items()
        if name not in (*TOKEN_VARIABLES, "GITHUB_ACTIONS")
    }
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            test,
            "-p",
            "no:cacheprovider",
            f"--numprocesses={processes}",
            *options,
        ],
        cwd=REPOSITORY,
        env={**kept, **variables},
        capture_output=True,
        text=True,
        timeout=PYTEST_SECONDS,
    )
    return completed.returncode, completed.stdout


def outcomes_of(output: str) -> dict[str, int]:
    counts = output.splitlines()[-1].strip("= ").rpartition(" in ")[0]
    return {
        outcome: int(count)
        for count, outcome in re.findall(r"(\d+) ([a-z]+)", counts)
        if outcome not in NOT_OUTCOMES
    }


@pytest.mark.parametrize(
    ("last_line", "outcomes"),
    [
        ("===== 1 failed, 2 warnings in 1.13s =====", {"failed": 1}),
        ("===== 1 passed, 1 warning in 0.42s =====", {"passed": 1}),
        ("===== 1 passed, 18 deselected in 0.40s =====", {"passed": 1}),
        (
            "== 2 passed, 17 deselected, 3 warnings in 100.52s (0:01:40) ==",
            {"passed": 2},
        ),
        (
            "===== 1 failed, 1 passed, 1 skipped, 2 errors in 2.01s =====",
            {"failed": 1, "passed": 1, "skipped": 1, "errors": 2},
        ),
        ("===== no tests ran in 0.01s =====", {}),
    ],
)
def test_outcomes_of_a_run_are_its_tests_and_not_its_warnings_or_what_was_left_out(
    last_line: str, outcomes: dict[str, int]
) -> None:
    assert outcomes_of(f"what the tests printed\n{last_line}\n") == outcomes


@pytest.mark.modal
def test_modal_token_of_the_environment_signs_in() -> None:
    assert modal.Workspace.from_context().hydrate().name


def take_the_time_told() -> None:
    time.sleep(float(os.environ.get(SECONDS_TO_TAKE_VARIABLE, "0")))


@pytest.fixture
def cleans_up() -> Iterator[None]:
    try:
        yield
    finally:
        left_behind = os.environ.get(LEFT_BEHIND_VARIABLE)
        if left_behind:
            Path(left_behind).unlink(missing_ok=True)


@pytest.fixture
def slow_to_set_up(cleans_up: None) -> Iterator[None]:
    take_the_time_told()
    yield


@pytest.mark.modal(seconds=1)
def test_modal_test_takes_as_long_as_it_is_told_to(cleans_up: None) -> None:
    take_the_time_told()


@pytest.mark.modal(seconds=1)
def test_setup_of_a_modal_test_takes_as_long_as_told(slow_to_set_up: None) -> None:
    pass


def test_test_without_the_marker_sees_no_modal_token() -> None:
    assert [name for name in TOKEN_VARIABLES if name in os.environ] == []


@pytest.mark.parametrize(
    "variables",
    [
        {},
        {"MODAL_TOKEN_ID": "", "MODAL_TOKEN_SECRET": ""},
        {"MODAL_TOKEN_ID": "ak-only-the-id"},
        {"MODAL_TOKEN_SECRET": "as-only-the-secret"},
    ],
    ids=["neither", "both-empty", "only-the-id", "only-the-secret"],
)
def test_marked_test_without_a_modal_token_is_skipped_and_named_as_not_run(
    variables: dict[str, str],
) -> None:
    status, output = run_pytest(SIGNS_IN, **variables)

    assert status == 0
    assert outcomes_of(output) == {"skipped": 1}
    assert NOT_RUN in output
    assert f"  {SIGNS_IN}" in output.splitlines()
    assert "::warning" not in output


def test_run_on_several_processes_names_every_test_it_did_not_run_in_their_order() -> (
    None
):
    status, output = run_pytest(THIS_FILE, "-m", "modal", processes=2)

    assert status == 0
    assert outcomes_of(output) == {"skipped": len(NEED_MODAL)}
    lines = output.splitlines()
    title = lines.index(
        f" NOT RUN: {len(NEED_MODAL)} tests that need Modal ".center(80, "=")
    )
    listed = lines[title + 2 : title + 2 + len(NEED_MODAL)]
    assert listed == [f"  {THIS_FILE}::{test}" for test in NEED_MODAL]


def test_marked_test_without_a_modal_token_warns_in_github_actions() -> None:
    _, output = run_pytest(SIGNS_IN, GITHUB_ACTIONS="true")

    assert [
        line.partition("::")[0::2]
        for line in output.splitlines()
        if line.startswith("::warning")
    ] == [
        (
            "",
            f"warning title={NOT_RUN}::MODAL_TOKEN_ID and MODAL_TOKEN_SECRET "
            "are not both set in this run, so nothing was checked against Modal.",
        )
    ]


def test_marked_test_with_a_modal_token_is_not_skipped() -> None:
    status, output = run_pytest(
        SIGNS_IN,
        "--setup-plan",
        MODAL_TOKEN_ID="ak-any",
        MODAL_TOKEN_SECRET="as-any",
    )

    assert status == 0
    assert f"{SIGNS_IN} (fixtures used:" in output
    assert "skipped" not in output.splitlines()[-1]
    assert "NOT RUN" not in output
    assert "::warning" not in output


def test_run_without_a_marked_test_names_nothing_as_not_run() -> None:
    status, output = run_pytest(SEES_NO_TOKEN)

    assert status == 0
    assert outcomes_of(output) == {"passed": 1}
    assert "NOT RUN" not in output


def test_marked_test_that_was_not_selected_is_not_named_as_not_run() -> None:
    status, output = run_pytest(THIS_FILE, "-k", "sees_no_modal_token")

    assert status == 0
    assert outcomes_of(output) == {"passed": 1}
    assert "NOT RUN" not in output


def test_modal_token_of_the_environment_is_hidden_from_a_test_without_the_marker() -> (
    None
):
    status, output = run_pytest(
        SEES_NO_TOKEN, MODAL_TOKEN_ID="ak-any", MODAL_TOKEN_SECRET="as-any"
    )

    assert status == 0
    assert outcomes_of(output) == {"passed": 1}


@pytest.mark.parametrize(
    ("test", "part"),
    [(TAKES_TOO_LONG, "body"), (SETUP_TAKES_TOO_LONG, "setup")],
    ids=["body", "setup"],
)
def test_modal_test_that_takes_too_long_is_stopped_and_its_fixtures_still_clean_up(
    tmp_path: Path, test: str, part: str
) -> None:
    left_behind = tmp_path / "left-behind"
    left_behind.touch()

    status, output = run_pytest(
        test,
        **ANY_TOKEN,
        **{SECONDS_TO_TAKE_VARIABLE: "60", LEFT_BEHIND_VARIABLE: str(left_behind)},
    )

    assert status == 1
    assert outcomes_of(output) in ({"failed": 1}, {"error": 1})
    assert (
        f"The {part} of this test that needs Modal took longer than 1 seconds "
        "and was stopped."
    ) in output
    assert "take_the_time_told" in output
    assert not left_behind.exists()


def test_modal_test_that_ends_in_time_passes_under_its_limit(tmp_path: Path) -> None:
    left_behind = tmp_path / "left-behind"
    left_behind.touch()

    status, output = run_pytest(
        THIS_FILE,
        "-k",
        "as_it_is_told_to or as_long_as_told",
        **ANY_TOKEN,
        **{LEFT_BEHIND_VARIABLE: str(left_behind)},
    )

    assert status == 0
    assert outcomes_of(output) == {"passed": 2}
    assert not left_behind.exists()


def test_run_with_a_modal_token_is_in_one_process_however_many_it_is_asked_for() -> (
    None
):
    status, output = run_pytest(
        THIS_FILE,
        "-k",
        "as_it_is_told_to or as_long_as_told or sees_no_modal_token",
        "-v",
        processes=2,
        **ANY_TOKEN,
    )

    assert status == 0
    assert outcomes_of(output) == {"passed": 3}
    assert ONE_PROCESS in output.splitlines()
    assert "gw0" not in output


def test_run_without_a_modal_token_is_in_as_many_processes_as_it_is_asked_for() -> None:
    status, output = run_pytest(THIS_FILE, "-k", "outcomes_of_a_run", "-v", processes=2)

    assert status == 0
    assert outcomes_of(output) == {"passed": 6}
    assert ONE_PROCESS not in output
    assert {process for process, _ in RAN_IN.findall(output)} == {"gw0", "gw1"}


@pytest.mark.modal
def test_modal_test_writes_into_the_registers_it_opens_by_their_names() -> None:
    jobs, storages = register_named(), storages_named()
    jobs["job-of-a-test"] = "the storage of the job"
    storages["storage-of-a-test"] = 30
    tell = os.environ.get(OPENED_VARIABLE)
    if tell:
        Path(tell).write_text(f"{jobs.name}\n{storages.name}")
        raise AssertionError("The test fails after it wrote into the registers")


def dicts_on_modal() -> set[str]:
    return {found.name for found in modal.Dict.objects.list()}


@pytest.mark.modal
def test_registers_of_a_modal_test_are_its_own_and_are_gone_after_it_although_it_failed(
    tmp_path: Path,
) -> None:
    before = dicts_on_modal()
    token = {name: os.environ[name] for name in TOKEN_VARIABLES}

    status, output = run_pytest(
        WRITES_INTO_THE_REGISTERS, **token, **{OPENED_VARIABLE: str(tmp_path / "told")}
    )

    assert status == 1
    assert outcomes_of(output) == {"failed": 1}
    jobs, storages = (tmp_path / "told").read_text().splitlines()
    assert jobs != storages
    assert jobs.startswith(TEST_NAME) and jobs.endswith("-jobs")
    assert storages.startswith(TEST_NAME) and storages.endswith("-storages")
    after = dicts_on_modal()
    assert not after & {jobs, storages}
    assert after & {REGISTER, STORAGES} == before & {REGISTER, STORAGES}


def test_registers_a_test_without_the_marker_would_open_keep_their_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = []
    monkeypatch.setattr(
        modal.Dict, "from_name", lambda name, **settings: opened.append(name)
    )

    register_named()
    storages_named()

    assert opened == ["berd-jobs", "berd-storages"]
