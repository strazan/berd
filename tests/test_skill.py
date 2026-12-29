import argparse
import asyncio
import io
import json
import re
import shlex
import tempfile
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, get_args

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import TextContent
from PIL import Image

from berd import cli, mcp_server, operations, workstation, workstation_tools
from berd.backends.cost_limit import reached
from berd.backends.job_estimate import above_the_limit
from berd.backends.local import (
    BLENDER_VARIABLE,
    FFMPEG_VARIABLE,
    LocalBackend,
)
from berd.backends.modal_backend import (
    MAX_COST_VARIABLE,
    MAX_WORKERS_VARIABLE,
    START_MINUTES_VARIABLE,
)
from berd.connect import BlenderHost, servers_on
from berd.core.job import (
    FROM_A_CHUNK,
    FROM_A_FIRST_FRAME,
    Estimate,
    JobSpec,
    JobState,
    WaitingForAWorker,
    Workers,
    frame_key,
    spec_key,
    video_key,
)
from berd.core.live_blender import PORT_VARIABLE, LiveBlender
from berd.core.local_storage import LocalFolderStorage
from berd.core.look import Look, Mode
from berd.core.snapshot import Manifest, PackedFile, manifest_key
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.modal_token import VARIABLES as MODAL_TOKEN_VARIABLES
from berd.operations import MAX_WAIT_SECONDS, OperationError
from berd.workstation import WorkstationError

AGENT_DIR = Path(__file__).resolve().parent.parent / "src" / "berd" / "agent"
SKILL = AGENT_DIR / "render-flow" / "SKILL.md"
WAITING_FOR_A_MACHINE = "waiting_for_a_machine"
NEVER_STARTED = "| The workstation never started |"
SKILLS = sorted(AGENT_DIR.glob("*/SKILL.md"))
GUIDE = AGENT_DIR.parent.parent.parent / "GUIDE.md"
THE_SHORT_JOB = "berd submit <snapshot id> --frames 1-24 --resolution 50%"
WHAT_THE_TOOL_OF_THE_SHORT_JOB_TAKES = '`frames` "1-24" and `resolution` "50%"'
SUBMIT_WITH_FRAMES = re.compile(r"`(berd submit [^`]*--frames[^`]*)`")
STEP_5_OF_THE_GUIDE = re.compile(
    r"\n5\. \*\*From nothing to a video\.\*\*.*?\n6\. ", re.S
)
FIRST_TOOL_OF_A_ROW = re.compile(r"^ *\| [^|]+ \| `(\w+)`", re.M)
TOOLS_FROM_NOTHING_TO_A_VIDEO = [
    "start_workstation",
    "look",
    "save_snapshot",
    "stop_workstation",
    "submit_render",
    "job_status",
    "submit_render",
    "fetch_preview_frame",
    "fetch_video",
]
WHEN_THE_SKILL_STOPS_A_WORKSTATION = [
    "**Stop it once the snapshot is saved, when the scene is finished.**",
    "and nothing more is to change in the scene, call `stop_workstation`, then submit",
    "**Keep it while the scene is still worked on.** What you changed with "
    "`run_python`, or built there with no file, is in the snapshot only, and "
    "nothing opens a snapshot in a workstation",
    "and the scene is finished, call `stop_workstation` now, before you submit",
    "`berd down` once the snapshot is saved and the scene is finished",
    "a look at the scene while the job renders",
    "call `start_workstation` again, with the scene file as `scene`. It opens the "
    "file as it is on the machine",
    "make those changes again",
]
WHEN_THE_GUIDE_STOPS_A_WORKSTATION = [
    "**The workstation is stopped once the snapshot is saved, when the scene is "
    "finished.**",
    "before the submit",
    "**While the scene is still worked on, the workstation stays.** What was "
    "changed in it with `run_python`, or built there with no file, is in the "
    "snapshot only, and nothing opens a snapshot in a workstation",
    "`berd down` once the snapshot is saved and the scene is finished",
    "a look at the scene while the job renders",
    "**`berd up --scene FILE`, or `start_workstation` with `scene`, brings a "
    "workstation back,** with the scene file as it is on this machine",
    "it is changed again",
]
WHAT_THE_SHORT_JOB_RESTS_ON = [
    "stopped at its estimate",
    "24 frames at half the size",
    "250 frames at 1920 by 1080",
    "6.3 seconds a frame",
    "40 minutes of a worker and $0.72",
    "about 10 minutes and $0.68",
    "about 10 seconds of a worker and $0.003",
    "nobody to ask",
]
STOPPED_AT_ITS_ESTIMATE = "**A job that was stopped at its estimate.**"
WHAT_SUCH_A_JOB_SAYS = ["the whole job costs", "its cost limit"]
REACHED_ITS_COST_LIMIT = "**A job that reached its cost limit.**"
WHAT_A_JOB_AT_ITS_LIMIT_SAYS = "the job reached its cost limit"
WHAT_THE_SHORT_JOB_IS_NOT = [
    "**What the short job is for:** seeing the picture, and that the scene renders "
    "through to a video. It is not a price of the whole job",
    "most of what a short job costs is the start of its workers and of Blender",
    "which cost $0.20 and not $0.69",
    "The price of the whole job is the one `last_error` of the stopped job names",
]
HOST = BlenderHost("host", "user", 22, None, "berd", "blender-mcp")
COLUMNS = ["Step", "Tool", "Arguments", "Command", "Returns"]
CODE = re.compile(r"`([^`]+)`")
ARGUMENT = re.compile(r"`(\w+)`( \(optional\))?")
MODE = re.compile(r'`mode` "(\w+)"')
WAIT = re.compile(r"`wait_seconds` (\d+)")
SERVER = re.compile(r"MCP server `([^`]+)`")
STEP_THAT_SUBMITS = re.compile(
    r"^\d+\. \*\*Submit the render\.\*\*.*?(?=^\d+\. )", re.M | re.S
)
PLACEHOLDER = re.compile(r"<([^>]+)>")
OPERATIONS = ["snapshot", "submit", "status", "fetch_preview", "fetch_video", "cancel"]
COMMANDS_THAT_ARE_NO_STEP = {
    "demo",
    "setup",
    "mcp",
    "connect",
    "skills",
    "blender",
    "deploy",
    "menubar",
}
COMMANDS_WITHOUT_A_TOOL = {"cost", "fetch", "jobs", "running", "stop"}
COMMANDS_THAT_DO_SEVERAL_STEPS = {"render"}
WORK_OF_THE_WORKSTATION = ["started", "down"]
WORK_ON_THE_SCENE = ["look", "run_python"]
RESERVED_BY_CLAUDE = ("anthropic", "claude")
MAX_NAME_CHARACTERS = 64
MAX_DESCRIPTION_CHARACTERS = 1024
MAX_BODY_LINES = 500
JOB_ID = "5c07d2e9a1b4"
SNAPSHOT_ID = "3f9a1c0b77e2"
IDS = {
    "snapshot_id": SNAPSHOT_ID,
    "job_id": JOB_ID,
    "mode": "render",
    "code": "result = {}",
}
SAMPLES = {
    "snapshot id": SNAPSHOT_ID,
    "job id": JOB_ID,
    "folder": "project",
    "frame": "3",
    "frames": "1-24",
    "resolution": "50%",
    "samples": "250",
    "pixels": "512",
    "minutes": "5",
    "seconds": "5",
    "path": "tool",
    "dollars": "2.5",
    "file": "scene.blend",
    "mode": "render",
    "code": "result={}",
}
STARTED = {
    "workstation": "ws-3f9a1c0b",
    "state": "running",
    "viewer": "https://viewer",
    "watch": "https://watch",
    "ends_at": "2026-11-27T20:15:17+00:00",
    "idle_minutes": 10,
    "storage": "modal://scenes",
    "gpu": None,
    "dollars_per_hour": 0.38,
    "dollars_per_hour_every_core_busy": 2.65,
    "drawn_by": {"type": "CPU", "name": "llvmpipe (LLVM 19.1.7, 256 bits)"},
    "renders_on": [{"type": "CPU", "name": "AMD EPYC 9R14"}],
    "note": None,
    "stop": "berd down --name ws-3f9a1c0b",
    "scene": {
        "file": "/root/scenes/3f9a1c0b/scene.blend",
        "missing_files": [],
        "files_sent": 0,
        "not_sent": [],
    },
}
MANIFEST = Manifest(
    snapshot_id=SNAPSHOT_ID,
    created_at="2026-11-25T23:10:00+00:00",
    blender_version="5.2.5",
    source=None,
    scene="Scene",
    engine="CYCLES",
    frame_start=3,
    frame_end=10,
    frame_step=1,
    frame_rate=24,
    resolution=(16, 16),
    size=5,
    sha256="ab" * 32,
    files=(PackedFile(path="scene.blend", size=5, sha256="cd" * 32),),
    findings=(),
)
SPEC = JobSpec(
    snapshot_id=SNAPSHOT_ID,
    blender_version=MANIFEST.blender_version,
    frame_start=MANIFEST.frame_start,
    frame_end=MANIFEST.frame_end,
    frame_rate=MANIFEST.frame_rate,
)


@dataclass(frozen=True)
class Step:
    tool: str
    required: list[str]
    optional: list[str]
    command: str | None
    returns: set[str]


def skill(path: Path = SKILL) -> tuple[dict[str, str], str]:
    frontmatter, body = re.fullmatch(
        r"---\n(.+?)\n---\n\n(.+)", path.read_text(), re.DOTALL
    ).groups()
    return dict(line.split(": ", 1) for line in frontmatter.splitlines()), body


def steps() -> list[Step]:
    rows = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in skill()[1].splitlines()
        if line.startswith("|")
    ]
    header, _, *rows = [row for row in rows if len(row) == len(COLUMNS)]
    assert header == COLUMNS
    found = []
    for _, tool, arguments, command, returns in rows:
        named = ARGUMENT.findall(arguments)
        found.append(
            Step(
                tool=CODE.fullmatch(tool)[1],
                required=[name for name, optional in named if not optional],
                optional=[name for name, optional in named if optional],
                command=CODE.fullmatch(command)[1] if command != "none" else None,
                returns=set(CODE.findall(returns)),
            )
        )
    return found


def arguments_of(command: str) -> list[str]:
    program, *arguments = shlex.split(
        PLACEHOLDER.sub(lambda named: SAMPLES[named[1]], command)
    )
    assert program == cli.command_line().prog
    return arguments


def commands_in(text: str) -> list[str]:
    program = cli.command_line().prog
    return [code for code in CODE.findall(text) if code.startswith(f"{program} ")]


def commands_of(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    [commands] = [
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    return dict(commands.choices)


def jpeg() -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (16, 16), (128, 128, 128)).save(data, format="JPEG")
    return data.getvalue()


def png() -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (16, 16), (128, 128, 128)).save(data, format="PNG")
    return data.getvalue()


def answer_of_tool(step: Step) -> dict[str, Any]:
    arguments = {name: IDS[name] for name in step.required}
    content = asyncio.run(mcp_server.server.call_tool(step.tool, arguments))
    answer: dict[str, Any] = {}
    for part in content:
        if isinstance(part, TextContent):
            answer |= json.loads(part.text)
    return answer


def answer_of_command(step: Step, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    assert cli.main(arguments_of(step.command)) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def finished_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, machine_has_a_modal_token: None
) -> None:
    storage = LocalFolderStorage(tmp_path / "storage")
    storage.put(manifest_key(SNAPSHOT_ID), MANIFEST.to_json().encode())
    storage.put(spec_key(JOB_ID), SPEC.to_json().encode())
    storage.put(frame_key(JOB_ID, SPEC.frame_start), png())
    storage.put(video_key(JOB_ID), b"the video")
    looked = Look(image=jpeg(), path=tmp_path / "latest.jpg", seconds=0.1)
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path / "storage"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(operations, "look_at_blender", lambda mode, blender: looked)
    monkeypatch.setattr(LiveBlender, "run", lambda blender, code: {})
    monkeypatch.setattr(operations, "save_snapshot", lambda *_, **__: MANIFEST)
    monkeypatch.setattr(LocalBackend, "check", lambda backend, job: None)
    monkeypatch.setattr(LocalBackend, "submit", lambda backend, job: JOB_ID)
    monkeypatch.setattr(workstation, "started", lambda *_: dict(STARTED))
    monkeypatch.setattr(
        workstation, "down", lambda name: {"workstation": name, "state": "stopped"}
    )


@pytest.mark.parametrize("path", SKILLS, ids=lambda path: path.parent.name)
def test_skill_has_a_name_and_a_description_that_cursor_and_claude_accept(
    path: Path,
) -> None:
    fields, body = skill(path)

    name, description = fields["name"], fields["description"]
    assert list(fields) == ["name", "description"]
    assert name == path.parent.name
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name)
    assert len(name) <= MAX_NAME_CHARACTERS
    assert not any(word in name for word in RESERVED_BY_CLAUDE)
    assert 0 < len(description) <= MAX_DESCRIPTION_CHARACTERS
    assert not any(mark in description for mark in ("<", ">", ": ", " #"))
    assert len(body.splitlines()) <= MAX_BODY_LINES


def test_skill_has_a_step_for_every_tool_of_the_server_with_its_arguments() -> None:
    served = {
        tool.name: (
            tool.inputSchema.get("required", []),
            list(tool.inputSchema["properties"]),
        )
        for tool in asyncio.run(mcp_server.server.list_tools())
    }

    named = {
        step.tool: (step.required, step.required + step.optional) for step in steps()
    }
    assert named == served
    assert SERVER.findall(skill()[1]) == [mcp_server.server.name]


def test_skill_has_a_step_for_every_command_of_berd_that_is_not_about_setup() -> None:
    commands = set(commands_of(cli.command_line())) - COMMANDS_THAT_ARE_NO_STEP
    of_one_step = commands - COMMANDS_THAT_DO_SEVERAL_STEPS

    named = [arguments_of(step.command)[0] for step in steps() if step.command]
    assert sorted(named) == sorted(of_one_step - COMMANDS_WITHOUT_A_TOOL)


def test_skill_gives_the_command_line_of_every_command_that_has_no_tool() -> None:
    body = skill()[1]

    named = {arguments_of(command)[0] for command in commands_in(body)}
    assert named >= COMMANDS_WITHOUT_A_TOOL
    assert "**Some commands have no tool.** `berd fetch <job id> <folder>`" in body


def test_every_command_line_in_the_skill_is_one_berd_understands() -> None:
    parser = cli.command_line()
    commands = commands_in(skill()[1])

    for command in commands:
        name, *arguments = arguments_of(command)
        options = {argument for argument in arguments if argument.startswith("--")}
        parser.parse_args([name, *arguments])
        assert options <= set(commands_of(parser)[name]._option_string_actions)
    assert {step.command for step in steps() if step.command} <= set(commands)


@pytest.mark.usefixtures("machine_has_a_modal_token")
def test_command_of_a_step_does_the_work_of_its_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[str] = []

    def recording(name: str, error: type[Exception] = OperationError) -> Any:
        def work(*arguments: object, **options: object) -> None:
            done.append(name)
            raise error("recorded")

        return work

    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path))
    for name in [*OPERATIONS, *WORK_ON_THE_SCENE]:
        monkeypatch.setattr(operations, name, recording(name))
    for name in WORK_OF_THE_WORKSTATION:
        monkeypatch.setattr(workstation, name, recording(name, WorkstationError))
    with_a_command = [step for step in steps() if step.command]

    for step in with_a_command:
        arguments = {name: IDS[name] for name in step.required}
        with pytest.raises(ToolError, match="recorded"):
            asyncio.run(mcp_server.server.call_tool(step.tool, arguments))
        assert cli.main(arguments_of(step.command)) == 1

    assert done[0::2] == done[1::2]
    assert sorted(done[0::2]) == sorted(
        [*OPERATIONS, *WORK_ON_THE_SCENE, *WORK_OF_THE_WORKSTATION]
    )


@pytest.mark.usefixtures("finished_job")
def test_tool_and_command_of_a_step_return_the_fields_the_skill_names(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for step in steps():
        assert step.returns <= set(answer_of_tool(step)), step.tool
        if step.command:
            assert step.returns <= set(answer_of_command(step, capsys)), step.command


def test_short_job_of_the_skill_is_24_frames_at_half_the_resolution_of_the_same_snapshot() -> (
    None
):
    body = skill()[1]
    whole = replace(MANIFEST, frame_start=1, frame_end=250, resolution=(1920, 1080))

    asked = cli.command_line().parse_args(arguments_of(THE_SHORT_JOB))

    assert f"`{THE_SHORT_JOB}`" in body
    assert WHAT_THE_TOOL_OF_THE_SHORT_JOB_TAKES in body
    assert asked.snapshot == SNAPSHOT_ID
    assert operations.frames_of_the_job(whole, asked.frames) == (1, 24)
    assert operations.resolution_of_the_job(whole, asked.resolution) == (960, 540)
    assert (
        "run_python"
        not in body.split(STOPPED_AT_ITS_ESTIMATE)[1].split("**A long job.**")[0]
    )


def test_skill_knows_a_job_that_was_stopped_at_its_estimate_by_what_it_says() -> None:
    estimate = Estimate(seconds=600, cost=4.2, frames=3, seconds_per_frame=12.4)
    stopped = str(above_the_limit(estimate, 1.0))
    [told] = [
        line for line in skill()[1].splitlines() if STOPPED_AT_ITS_ESTIMATE in line
    ]

    for words in WHAT_SUCH_A_JOB_SAYS:
        assert words in stopped
        assert words in told


def test_skill_and_guide_give_a_job_that_reached_its_cost_limit_the_short_job_too() -> (
    None
):
    body, guide = skill()[1], GUIDE.read_text()
    stopped = str(reached(1.0))
    [told] = [line for line in body.splitlines() if REACHED_ITS_COST_LIMIT in line]
    [read] = [
        line
        for line in guide.splitlines()
        if "**A job that reached its cost limit gets the same two ways on.**" in line
    ]

    assert WHAT_A_JOB_AT_ITS_LIMIT_SAYS in stopped.lower()
    assert WHAT_A_JOB_AT_ITS_LIMIT_SAYS in told
    assert f"`{stopped.split(' of $')[0]} of …`" in read
    for line in (told, read):
        assert "`frames_done`" in line
    assert "the short job, as above" in told
    assert "stopped at its estimate or at its cost limit: start a short job" in guide


def test_short_job_is_for_the_picture_and_not_a_price_by_multiplication() -> None:
    body, guide = skill()[1], GUIDE.read_text()

    for text in (" ".join(body.split()), " ".join(guide.split())):
        for words in WHAT_THE_SHORT_JOB_IS_NOT:
            assert words in text, words
        assert "at four times the pixels" not in text


def test_skill_knows_a_workstation_that_waits_for_a_machine_by_what_the_tool_says() -> (
    None
):
    body = skill()[1]
    starting = workstation_tools.still_starting("bert", workstation_tools.START_TOOL)
    never_started = str(workstation.never_started("bert", workstation.GPU))
    [told] = [line for line in body.splitlines() if line.startswith(NEVER_STARTED)]

    assert WAITING_FOR_A_MACHINE in starting
    assert f"`{WAITING_FOR_A_MACHINE}` is not null" in body
    for words in ("never started", f"{workstation.MACHINE_MINUTES:g} minutes"):
        assert words in never_started
        assert words in told
    assert f"After {workstation.MACHINE_MINUTES:g} minutes without a machine" in body


def test_skill_knows_a_stop_that_cannot_say_stopped_by_what_the_tool_says() -> None:
    body = skill()[1]
    told = workstation_tools.may_still_start("bert")["next"]

    for words in ("may still start", "again in a minute"):
        assert words in told
        assert words in body


def test_guide_gives_the_short_job_as_the_skill_does() -> None:
    body, guide = skill()[1], GUIDE.read_text()
    said, read = " ".join(body.split()), " ".join(guide.split())

    for text in (said, read):
        assert f"`{THE_SHORT_JOB}`" in text
        assert WHAT_THE_TOOL_OF_THE_SHORT_JOB_TAKES in text
        assert "no second snapshot is saved" in text
    submits = [
        submit
        for line in guide.splitlines()
        if "short job" in line
        for submit in SUBMIT_WITH_FRAMES.findall(line)
    ]
    assert submits == [THE_SHORT_JOB] * 3
    for figure in WHAT_THE_SHORT_JOB_RESTS_ON:
        assert figure in said, figure
        assert figure in read, figure


def test_workstation_is_stopped_once_the_snapshot_is_saved_and_before_the_submit() -> (
    None
):
    body, guide = skill()[1], GUIDE.read_text()
    said, read = " ".join(body.split()), " ".join(guide.split())
    [step_5] = STEP_5_OF_THE_GUIDE.findall(guide)

    assert FIRST_TOOL_OF_A_ROW.findall(step_5) == TOOLS_FROM_NOTHING_TO_A_VIDEO
    for words in WHEN_THE_SKILL_STOPS_A_WORKSTATION:
        assert words in said, words
    for words in WHEN_THE_GUIDE_STOPS_A_WORKSTATION:
        assert words in read, words
    for text in (said, read):
        assert "once the job has its estimate" not in text
        assert text.index("once the snapshot is saved, when the scene is") < text.index(
            "hile the scene is still worked on"
        )


def test_guide_quotes_the_refusal_of_frames_that_are_not_of_the_scene() -> None:
    snapshot = replace(
        MANIFEST, snapshot_id="4f9c2a7d1e3b", frame_start=1, frame_end=124
    )

    with pytest.raises(OperationError) as refused:
        operations.frames_of_the_job(snapshot, "120-130")

    assert f"nothing starts: `{refused.value}`" in GUIDE.read_text()
    assert "new snapshot" not in str(refused.value)


def test_skill_deploys_before_the_first_job_in_the_step_that_submits() -> None:
    [step] = STEP_THAT_SUBMITS.findall(skill()[1])

    assert step.index("`berd deploy`") < step.index("before you submit")


def test_skill_names_every_state_a_job_can_be_in() -> None:
    named = set(CODE.findall(skill()[1]))

    assert {state.value for state in JobState} <= named


def test_skill_asks_job_status_for_the_longest_wait_and_no_longer() -> None:
    waits = WAIT.findall(skill()[1])

    assert set(waits) == {str(MAX_WAIT_SECONDS)}


@pytest.mark.usefixtures("finished_job")
def test_skill_names_nothing_that_berd_does_not_have(
    capsys: pytest.CaptureFixture[str],
) -> None:
    body = skill()[1]
    program = cli.command_line().prog
    known = {
        program,
        mcp_server.server.name,
        *servers_on(HOST, "ssh"),
        STORAGE_VARIABLE,
        BLENDER_VARIABLE,
        FFMPEG_VARIABLE,
        MAX_COST_VARIABLE,
        MAX_WORKERS_VARIABLE,
        START_MINUTES_VARIABLE,
        PORT_VARIABLE,
        *MODAL_TOKEN_VARIABLES,
        *(state.value for state in JobState),
        FROM_A_FIRST_FRAME,
        FROM_A_CHUNK,
        *(of_a_wait.name for of_a_wait in fields(WaitingForAWorker)),
        *(of_the_workers.name for of_the_workers in fields(Workers)),
        *workstation_tools.still_starting("bert", workstation_tools.START_TOOL),
    }
    for tool in asyncio.run(mcp_server.server.list_tools()):
        known |= {tool.name, *tool.inputSchema["properties"]}
    for step in steps():
        answers = [answer_of_tool(step)]
        if step.command:
            answers.append(answer_of_command(step, capsys))
        for answer in answers:
            known |= set(answer)
            for part in answer.values():
                if isinstance(part, dict):
                    known |= set(part)

    named = set(CODE.findall(body)) - set(commands_in(body))
    assert sorted(named - known) == []
    assert set(MODE.findall(body)) <= set(get_args(Mode))
