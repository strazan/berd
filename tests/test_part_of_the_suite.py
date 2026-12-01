import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parent.parent
TESTS = REPOSITORY / "tests"
THIS_FILE = Path(__file__).relative_to(REPOSITORY).as_posix()
TAKES_ITS_TIME = f"{THIS_FILE}::test_test_that_takes_as_long_as_it_is_told_to"
IS_QUICK = f"{THIS_FILE}::test_test_that_is_quick"
OF_ANOTHER_FILE = "tests/test_another_file.py::test_that_did_not_run"
THESE_TWO = "takes_as_long_as_it_is_told_to or test_that_is_quick"
SECONDS_TO_TAKE_VARIABLE = "BERD_TEST_SECONDS_TO_TAKE"
PYTEST_SECONDS = 120
NOT_THE_WHOLE_SUITE = "NOT THE WHOLE SUITE, so no run before a merge: "
QUICK_LEFT_OUT = (
    "--quick left out the test functions that take half a second or more, which "
    "{listed} lists: {count}."
)
FOR_CHANGE_RAN = (
    "--for-change ran {chosen} of the {every} test files, those of what this "
    "checkout changes since origin/main."
)
USAGE_ERROR = 4
EVERY_TEST_FILE = None


def run_pytest(
    *options: str, slow_tests: Path, processes: int = 0, **variables: str
) -> tuple[int, list[str]]:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            f"--numprocesses={processes}",
            "-o",
            f"slow_tests={slow_tests}",
            *options,
        ],
        cwd=REPOSITORY,
        env={**os.environ, **variables},
        capture_output=True,
        text=True,
        timeout=PYTEST_SECONDS,
    )
    return completed.returncode, (completed.stdout + completed.stderr).splitlines()


@pytest.fixture
def listed(tmp_path: Path) -> Path:
    path = tmp_path / "slow_tests.txt"
    path.write_text(f"# what --quick leaves out\n{TAKES_ITS_TIME}\n")
    return path


def test_test_that_takes_as_long_as_it_is_told_to() -> None:
    time.sleep(float(os.environ.get(SECONDS_TO_TAKE_VARIABLE, "0")))


def test_test_that_is_quick() -> None:
    pass


@pytest.mark.parametrize("processes", [0, 2], ids=["one-process", "two-processes"])
def test_quick_run_leaves_the_listed_tests_out_and_says_last_that_it_is_not_the_whole(
    listed: Path, processes: int
) -> None:
    status, lines = run_pytest(
        THIS_FILE,
        "-k",
        THESE_TWO,
        "--quick",
        "-v",
        slow_tests=listed,
        processes=processes,
    )

    assert status == 0
    assert lines[-1] == NOT_THE_WHOLE_SUITE + QUICK_LEFT_OUT.format(
        listed=listed, count=1
    )
    assert "1 passed" in lines[-2]
    assert any(IS_QUICK in line and "PASSED" in line for line in lines)
    assert not any(TAKES_ITS_TIME in line and "PASSED" in line for line in lines)


def test_quick_run_says_before_its_tests_too_that_it_is_not_the_whole_suite(
    listed: Path,
) -> None:
    _, lines = run_pytest(THIS_FILE, "-k", THESE_TWO, "--quick", slow_tests=listed)

    said = NOT_THE_WHOLE_SUITE + QUICK_LEFT_OUT.format(listed=listed, count=1)
    assert lines.count(said) == 1
    assert lines.count(said.removesuffix(".")) == 1
    assert lines.index(said.removesuffix(".")) < lines.index(said)


def test_quick_run_whose_test_fails_still_ends_with_that_it_is_not_the_whole_suite(
    listed: Path,
) -> None:
    status, lines = run_pytest(
        THIS_FILE, "-k", "no_test_of_this_name", "--quick", slow_tests=listed
    )

    assert status != 0
    assert lines[-1].startswith(NOT_THE_WHOLE_SUITE)


def test_run_without_quick_runs_the_listed_tests_and_ends_with_the_line_of_pytest(
    listed: Path,
) -> None:
    status, lines = run_pytest(THIS_FILE, "-k", THESE_TWO, slow_tests=listed)

    assert status == 0
    assert "2 passed" in lines[-1]
    assert not any("NOT THE WHOLE SUITE" in line for line in lines)


def test_write_slow_tests_lists_what_took_half_a_second_for_the_files_that_ran(
    listed: Path,
) -> None:
    listed.write_text(f"# an earlier list\n{IS_QUICK}\n{OF_ANOTHER_FILE}\n")

    status, _ = run_pytest(
        THIS_FILE,
        "-k",
        THESE_TWO,
        "--write-slow-tests",
        slow_tests=listed,
        processes=2,
        **{SECONDS_TO_TAKE_VARIABLE: "0.6"},
    )

    assert status == 0
    written = [
        line for line in listed.read_text().splitlines() if not line.startswith("#")
    ]
    assert written == [OF_ANOTHER_FILE, TAKES_ITS_TIME]
    assert listed.read_text().startswith("# The test functions with a case that takes")


@pytest.mark.parametrize("part", ["--quick", "--for-change"])
def test_list_of_slow_tests_is_not_written_from_a_part_of_the_suite(
    listed: Path, part: str
) -> None:
    before = listed.read_text()

    status, lines = run_pytest(
        THIS_FILE, "-k", THESE_TWO, "--write-slow-tests", part, slow_tests=listed
    )

    assert status == USAGE_ERROR
    assert lines[-2].endswith("it goes with neither --quick nor --for-change.")
    assert lines[-1] == ""
    assert listed.read_text() == before


@pytest.mark.parametrize(
    ("changed", "of_it", "not_of_it"),
    [
        ("tests/test_rule.py", ["test_rule.py"], ["test_job.py"]),
        ("src/berd/core/job.py", ["test_job.py", "test_cli.py"], ["test_rule.py"]),
        ("src/berd/backends/second_try.py", ["test_second_try.py"], ["test_job.py"]),
        ("src/berd/locks/versions.toml", ["test_modal_app.py"], ["test_job.py"]),
        ("README.md", ["test_readme.py", "test_licence.py"], ["test_job.py"]),
    ],
)
def test_test_files_of_a_change_are_those_that_are_it_import_it_or_name_it(
    test_files_of: Callable[[set[str]], set[Path] | None],
    changed: str,
    of_it: list[str],
    not_of_it: list[str],
) -> None:
    chosen = test_files_of({changed})

    assert chosen is not None
    assert {TESTS / name for name in of_it} <= chosen
    assert not {TESTS / name for name in not_of_it} & chosen


@pytest.mark.parametrize(
    "changed",
    [
        "tests/conftest.py",
        "tests/blender_scripts/mcp_addon.py",
        "tests/slow_tests.txt",
        "pyproject.toml",
        "uv.lock",
        f"src/berd/{uuid.uuid4().hex}.py",
    ],
    ids=["conftest", "a-script-of-the-tests", "the-list", "pyproject", "lock", "new"],
)
def test_change_that_may_reach_any_test_gets_every_test_file(
    test_files_of: Callable[[set[str]], set[Path] | None], changed: str
) -> None:
    assert test_files_of({changed, "tests/test_rule.py"}) is EVERY_TEST_FILE


def test_change_to_the_site_alone_gets_no_test_file(
    test_files_of: Callable[[set[str]], set[Path] | None],
) -> None:
    assert test_files_of({"site/src/brief.ts", "site/package.json"}) == set()


def test_for_change_collects_the_files_of_this_checkout_and_says_when_that_is_a_part(
    test_files_of: Callable[[set[str]], set[Path] | None],
    changed_in_this_checkout: set[str],
    listed: Path,
) -> None:
    chosen = test_files_of(changed_in_this_checkout)
    every = sorted(TESTS.glob("test_*.py"))

    _, lines = run_pytest("--for-change", "--collect-only", "-q", slow_tests=listed)

    collected = {line.partition("::")[0] for line in lines if "::" in line}
    expected = every if chosen is EVERY_TEST_FILE else sorted(chosen)
    assert collected == {path.relative_to(REPOSITORY).as_posix() for path in expected}
    if chosen is EVERY_TEST_FILE:
        assert not any("NOT THE WHOLE SUITE" in line for line in lines)
    else:
        assert lines[-1] == NOT_THE_WHOLE_SUITE + FOR_CHANGE_RAN.format(
            chosen=len(chosen), every=len(every)
        )
