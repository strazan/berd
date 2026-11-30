import re
from pathlib import Path

from berd.cli import command_line

GUIDE = Path(__file__).resolve().parent.parent / "GUIDE.md"
LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def first_paragraph_of_the_guide() -> str:
    title, paragraph, _ = GUIDE.read_text().split("\n\n", 2)
    assert title == "# berd: the guide"
    return LINK.sub(r"\1", paragraph).replace("`", "")


def test_help_of_berd_opens_with_the_first_paragraph_of_the_guide() -> None:
    assert command_line().description == first_paragraph_of_the_guide()


def test_help_of_berd_says_that_a_job_on_modal_can_render_on_a_gpu() -> None:
    opening = command_line().format_help().split("\n\n")[1].replace("\n", " ")

    assert "workers with a GPU when it is submitted with --gpu" in opening
    assert "not built yet" not in opening
