import re
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github/workflows/release.yml"
TOP_LEVEL = re.compile(r"^(?=\S)", re.MULTILINE)
JOB = re.compile(r"^  (?=\S)", re.MULTILINE)
USES = re.compile(r"^\s+(?:- )?uses: (\S+)$", re.MULTILINE)
PINNED = re.compile(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}")
WRITE = re.compile(r"^\s+([\w-]+): write$", re.MULTILINE)


def blocks(text: str, start: re.Pattern[str]) -> dict[str, str]:
    parts = [part for part in start.split(text) if part.strip()]
    return {part.split(":", 1)[0]: part.split(":", 1)[1] for part in parts}


def top_level() -> dict[str, str]:
    return blocks(WORKFLOW.read_text(), TOP_LEVEL)


def jobs() -> dict[str, str]:
    return blocks(top_level()["jobs"], JOB)


def lines(block: str) -> list[str]:
    return [line.strip() for line in block.splitlines() if line.strip()]


def test_it_starts_on_a_v_tag_and_on_nothing_else() -> None:
    assert lines(top_level()["on"]) == ["push:", 'tags: ["v*"]']


def test_no_job_has_a_right_it_was_not_given_by_name() -> None:
    assert top_level()["permissions"].strip() == "{}"
    assert sorted(jobs()) == ["build", "publish"]


def test_build_job_may_read_the_repository_and_nothing_else() -> None:
    build = jobs()["build"]

    assert "permissions:\n      contents: read\n    steps:" in build
    assert WRITE.findall(build) == []
    assert "environment:" not in build


def test_publish_job_is_in_the_environment_pypi_with_a_token_for_pypi_only() -> None:
    publish = jobs()["publish"]

    assert "    environment: pypi\n" in publish
    assert "permissions:\n      id-token: write\n    steps:" in publish
    assert WRITE.findall(publish) == ["id-token"]
    assert "needs: build" in lines(publish)
    assert "actions/checkout" not in publish


def test_every_action_is_pinned_by_its_commit() -> None:
    used = USES.findall(WORKFLOW.read_text())

    assert len(used) == 5
    assert [action for action in used if not PINNED.fullmatch(action)] == []
