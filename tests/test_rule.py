import asyncio
import re
from pathlib import Path
from typing import get_args

import pytest

from blendercloud.core.look import Mode
from blendercloud.mcp_server import server

AGENT_DIR = Path(__file__).resolve().parent.parent / "src" / "blendercloud" / "agent"
RULE = AGENT_DIR / "fast-preview.md"


def rule_body(path: Path) -> str:
    return re.sub(r"\A---\n.*?\n---\n\n", "", path.read_text(), flags=re.DOTALL)


@pytest.mark.parametrize("form", ["fast-preview.mdc", "fast-preview/SKILL.md"])
def test_every_form_of_the_rule_has_the_same_text(form: str) -> None:
    assert (AGENT_DIR / form).read_text().startswith("---\n")
    assert rule_body(AGENT_DIR / form) == RULE.read_text()


def test_rule_tells_the_agent_when_to_use_each_mode_of_look() -> None:
    modes = re.findall(
        r'^- To check .+, call `look` with mode "(\w+)"\.$', RULE.read_text(), re.M
    )

    assert sorted(modes) == sorted(get_args(Mode))


def test_rule_sends_final_frames_to_a_tool_the_server_has() -> None:
    [named] = re.findall(
        r"^- Final frames are rendered with `(\w+)`, only when the user asks for them\.$",
        RULE.read_text(),
        re.M,
    )

    assert named in {tool.name for tool in asyncio.run(server.list_tools())}
