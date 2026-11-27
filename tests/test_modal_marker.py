import os
import subprocess
import sys
from pathlib import Path

import modal
import pytest

REPOSITORY = Path(__file__).resolve().parent.parent
THIS_FILE = Path(__file__).relative_to(REPOSITORY).as_posix()
SIGNS_IN = f"{THIS_FILE}::test_modal_token_of_the_environment_signs_in"
SEES_NO_TOKEN = f"{THIS_FILE}::test_test_without_the_marker_sees_no_modal_token"
TOKEN_VARIABLES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
NOT_RUN = "NOT RUN: 1 test that needs Modal"
PYTEST_SECONDS = 120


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
