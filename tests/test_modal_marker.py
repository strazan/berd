import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import modal
import pytest

REPOSITORY = Path(__file__).resolve().parent.parent
THIS_FILE = Path(__file__).relative_to(REPOSITORY).as_posix()
SIGNS_IN = f"{THIS_FILE}::test_modal_token_of_the_environment_signs_in"
SEES_NO_TOKEN = f"{THIS_FILE}::test_test_without_the_marker_sees_no_modal_token"
TOKEN_VARIABLES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
TAKES_TOO_LONG = f"{THIS_FILE}::test_modal_test_takes_as_long_as_it_is_told_to"
SETUP_TAKES_TOO_LONG = f"{THIS_FILE}::test_setup_of_a_modal_test_takes_as_long_as_told"
NOT_RUN = "NOT RUN: 1 test that needs Modal"
PYTEST_SECONDS = 120
SECONDS_TO_TAKE_VARIABLE = "BLENDERCLOUD_TEST_SECONDS_TO_TAKE"
LEFT_BEHIND_VARIABLE = "BLENDERCLOUD_TEST_LEFT_BEHIND"
ANY_TOKEN = {"MODAL_TOKEN_ID": "ak-any", "MODAL_TOKEN_SECRET": "as-any"}


def run_pytest(test: str, *options: str, **variables: str) -> tuple[int, str]:
    kept = {
        name: value
        for name, value in os.environ.items()
        if name not in (*TOKEN_VARIABLES, "GITHUB_ACTIONS")
    }
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", test, "-p", "no:cacheprovider", *options],
        cwd=REPOSITORY,
        env={**kept, **variables},
        capture_output=True,
        text=True,
        timeout=PYTEST_SECONDS,
    )
    return completed.returncode, completed.stdout


def counts_of(output: str) -> str:
    return output.splitlines()[-1].strip("= ").rpartition(" in ")[0]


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
    assert counts_of(output) == "1 skipped"
    assert NOT_RUN in output
    assert f"  {SIGNS_IN}" in output.splitlines()
    assert "::warning" not in output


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
    assert counts_of(output) == "1 passed"
    assert "NOT RUN" not in output


def test_marked_test_that_was_not_selected_is_not_named_as_not_run() -> None:
    status, output = run_pytest(THIS_FILE, "-k", "sees_no_modal_token")

    assert status == 0
    assert counts_of(output).startswith("1 passed, ")
    assert "NOT RUN" not in output


def test_modal_token_of_the_environment_is_hidden_from_a_test_without_the_marker() -> (
    None
):
    status, output = run_pytest(
        SEES_NO_TOKEN, MODAL_TOKEN_ID="ak-any", MODAL_TOKEN_SECRET="as-any"
    )

    assert status == 0
    assert counts_of(output) == "1 passed"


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
    assert counts_of(output) in ("1 failed", "1 error")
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
    assert counts_of(output).startswith("2 passed")
    assert not left_behind.exists()
