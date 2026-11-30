import asyncio
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from modal.exception import AuthError, ConflictError, InvalidError

from berd import (
    mcp_server,
    workstation,
    workstation_blender,
    workstation_tools,
)
from berd.core.live_blender import PORT_VARIABLE, LiveBlender
from berd.core.modal_sign_in import NO_TOKEN, token_found
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.operations import OperationError
from berd.workstation import (
    APP_NAME,
    WORKSTATION_VARIABLE,
    MayStillRunError,
    StartEndedError,
    WorkstationError,
    default_name,
)
from berd.workstation_blender import (
    WorkstationBlender,
    chosen_blender,
    use_workstation,
)

pytestmark = pytest.mark.usefixtures("machine_has_a_modal_token")
NO_WAIT = 0.05
LONG = 20.0


@dataclass
class Modal:
    ups: list[tuple[str, str | None]] = field(default_factory=list)
    gpus: list[str | None] = field(default_factory=list)
    given: dict[str, str | None] = field(default_factory=dict)
    downs: list[str] = field(default_factory=list)
    scenes: list[tuple[str, Path, Path | None]] = field(default_factory=list)
    running: set[str] = field(default_factory=set)
    may_start: threading.Event = field(default_factory=threading.Event)
    refuses: Exception | None = None
    without_a_machine: list[float | None] = field(default_factory=list)
    told_of_the_wait: threading.Event = field(default_factory=threading.Event)
    waiting: set[str] = field(default_factory=set)
    ends_when_told: bool = False

    def up(
        self,
        name: str,
        volume: str | None = None,
        gpu: str | None = None,
        without_a_machine: Callable[[float | None], object] | None = None,
        ended: threading.Event | None = None,
        before_the_answer: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self.ups.append((name, volume))
        self.gpus.append(gpu)
        for seconds in self.without_a_machine:
            self.waiting.add(name)
            assert without_a_machine is not None
            without_a_machine(seconds)
        self.told_of_the_wait.set()
        assert self.may_start.wait(LONG)
        self.waiting.discard(name)
        if self.ends_when_told and ended is not None and ended.is_set():
            raise StartEndedError(f"The start of workstation {name} was stopped.")
        if self.refuses is not None:
            raise self.refuses
        if gpu and self.given.setdefault(name, gpu) != gpu:
            raise WorkstationError(f"Workstation {name} runs without a GPU.")
        self.given.setdefault(name, gpu)
        self.running.add(name)
        answer = {
            "workstation": name,
            "state": "running",
            "viewer": "https://viewer",
            "watch": "https://watch",
            "gpu": self.given[name],
            "dollars_per_hour": 3.16 if self.given[name] else 0.38,
            "dollars_per_hour_every_core_busy": 3.91 if self.given[name] else 2.65,
            "stop": f"berd down --name {name}",
        }
        return before_the_answer(answer) if before_the_answer else answer

    def down(self, name: str) -> dict[str, Any]:
        self.downs.append(name)
        state = "stopped" if name in self.running | self.waiting else "not running"
        if name in self.waiting:
            self.refuses = ConflictError("Sandbox was cancelled by user")
            self.may_start.set()
        self.running.discard(name)
        return {"workstation": name, "state": state}

    def open_scene(
        self, name: str, scene: Path, project: Path | None
    ) -> dict[str, Any]:
        self.scenes.append((name, scene, project))
        return {"file": f"/root/scenes/{scene.name}", "missing_files": []}


@pytest.fixture
def modal_here(monkeypatch: pytest.MonkeyPatch) -> Iterator[Modal]:
    stand_in = Modal()
    stand_in.may_start.set()
    monkeypatch.setattr(workstation, "up", stand_in.up)
    monkeypatch.setattr(workstation, "down", stand_in.down)
    monkeypatch.setattr(workstation_tools, "open_scene", stand_in.open_scene)
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://scenes")
    monkeypatch.setenv(PORT_VARIABLE, "9001")
    monkeypatch.delenv(WORKSTATION_VARIABLE, raising=False)
    yield stand_in
    stand_in.may_start.set()
    for under_way in list(workstation_tools.UNDER_WAY.starts.values()):
        under_way.exception(LONG)
    workstation_tools.UNDER_WAY.starts.clear()
    workstation_tools.UNDER_WAY.with_a_gpu.clear()
    workstation_tools.UNDER_WAY.without_a_machine.clear()
    workstation_tools.UNDER_WAY.ended.clear()


@pytest.fixture
def film(tmp_path: Path) -> Path:
    folder = tmp_path / "film"
    (folder / "shots").mkdir(parents=True)
    (folder / "textures").mkdir()
    (folder / "shots" / "launch.blend").write_bytes(b"a scene")
    (folder / "textures" / "wood.png").write_bytes(b"wood")
    return folder


def answer_of(tool: str, **arguments: Any) -> dict[str, Any]:
    (content,) = asyncio.run(mcp_server.server.call_tool(tool, arguments))
    return json.loads(content.text)


def test_start_starts_the_workstation_of_this_machine_and_the_tools_then_use_it(
    modal_here: Modal,
) -> None:
    assert chosen_blender() == LiveBlender(port=9001)

    started = workstation_tools.start()

    name = default_name()
    assert modal_here.ups == [(name, "scenes")]
    assert chosen_blender() == WorkstationBlender(name, APP_NAME)
    assert started == {
        "workstation": name,
        "state": "running",
        "viewer": "https://viewer",
        "watch": "https://watch",
        "gpu": None,
        "dollars_per_hour": 0.38,
        "dollars_per_hour_every_core_busy": 2.65,
        "stop": f"the tool stop_workstation, or `berd down --name {name}` in a shell",
    }
    assert modal_here.scenes == []
    assert modal_here.gpus == [None]


def test_start_with_a_gpu_starts_the_workstation_with_the_gpu_and_tells_its_price(
    modal_here: Modal,
) -> None:
    started = workstation_tools.start(gpu=True)
    found = workstation_tools.start()

    assert modal_here.gpus == ["RTX-PRO-6000", None]
    for answer in (started, found):
        assert (answer["gpu"], answer["dollars_per_hour"]) == ("RTX-PRO-6000", 3.16)
        assert answer["dollars_per_hour_every_core_busy"] == 3.91
    assert workstation_tools.UNDER_WAY.with_a_gpu == set()


def test_start_with_a_gpu_refuses_the_workstation_that_runs_without_one(
    modal_here: Modal,
) -> None:
    workstation_tools.start()

    with pytest.raises(OperationError) as refusal:
        workstation_tools.start(gpu=True)

    assert str(refusal.value) == f"Workstation {default_name()} runs without a GPU."
    assert modal_here.downs == []


def test_start_with_a_gpu_that_joins_a_start_without_one_is_refused_once_it_runs(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    workstation_tools.start(wait=NO_WAIT)
    joined = workstation_tools.start(gpu=True, wait=NO_WAIT)
    modal_here.may_start.set()

    with pytest.raises(OperationError) as refusal:
        workstation_tools.start(gpu=True, wait=LONG)

    assert (joined["state"], joined["gpu"]) == ("starting", None)
    assert str(refusal.value) == f"Workstation {default_name()} runs without a GPU."


def test_start_with_a_gpu_that_takes_long_says_the_gpu_and_what_it_costs(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()

    starting = workstation_tools.start(gpu=True, wait=NO_WAIT)
    stopping = workstation_tools.stop(wait=NO_WAIT)

    for answer in (starting, stopping):
        assert answer["state"] == "starting"
        assert (answer["gpu"], answer["dollars_per_hour"]) == ("RTX-PRO-6000", 3.16)
        assert answer["dollars_per_hour_every_core_busy"] == 3.91


def test_tool_of_the_server_starts_a_workstation_with_a_gpu_only_when_asked(
    modal_here: Modal,
) -> None:
    without = answer_of("start_workstation")
    answer_of("stop_workstation")
    modal_here.given.clear()
    with_one = answer_of("start_workstation", gpu=True)

    assert modal_here.gpus == [None, "RTX-PRO-6000"]
    assert (without["gpu"], with_one["gpu"]) == (None, "RTX-PRO-6000")


def test_start_again_finds_the_workstation_and_starts_no_second_one(
    modal_here: Modal,
) -> None:
    first = workstation_tools.start()
    use_workstation(None)

    again = workstation_tools.start()

    assert again == first
    assert modal_here.running == {default_name()}
    assert chosen_blender() == WorkstationBlender(default_name(), APP_NAME)


def test_start_with_a_scene_opens_it_in_the_workstation(
    modal_here: Modal, tmp_path: Path
) -> None:
    scene = tmp_path / "launch.blend"
    scene.write_bytes(b"a scene")

    started = workstation_tools.start(scene)

    assert modal_here.scenes == [(default_name(), scene, None)]
    assert started["scene"] == {
        "file": "/root/scenes/launch.blend",
        "missing_files": [],
    }


def test_start_with_a_scene_and_the_folder_of_its_project_passes_both_on(
    modal_here: Modal, film: Path
) -> None:
    scene = film / "shots" / "launch.blend"

    workstation_tools.start(scene, film)

    assert modal_here.scenes == [(default_name(), scene, film)]


@pytest.mark.parametrize(
    ("scene", "project", "said"),
    [
        (
            None,
            "film",
            "{root}/film was named as the folder of a project, and no scene file of "
            "that project to open.",
        ),
        (
            "film/shots/launch.blend",
            "film/textures/wood.png",
            "{root}/film/textures/wood.png is not a folder on this machine, so it "
            "names no project.",
        ),
        (
            "film/shots/launch.blend",
            "no-folder",
            "{root}/no-folder is not a folder on this machine, so it names no project.",
        ),
        (
            "film/shots/launch.blend",
            "film/textures",
            "{root}/film/shots/launch.blend is not in the project folder "
            "{root}/film/textures. The project folder is the folder the scene file "
            "is in, or a folder above that one.",
        ),
        (
            "film/shots/launch.blend",
            "film/shots/../textures",
            "{root}/film/shots/launch.blend is not in the project folder "
            "{root}/film/shots/../textures. The project folder is the folder the "
            "scene file is in, or a folder above that one.",
        ),
        (
            "film/shots/no.blend",
            "film",
            "{root}/film/shots/no.blend is not a file on this machine, so there is "
            "no scene to open.",
        ),
    ],
)
def test_start_for_a_project_folder_that_cannot_hold_the_scene_starts_nothing(
    modal_here: Modal, film: Path, scene: str | None, project: str, said: str
) -> None:
    root = film.parent

    with pytest.raises(OperationError) as failure:
        workstation_tools.start(scene and root / scene, root / project)

    assert str(failure.value) == (
        f"{said.format(root=root)} No workstation was started."
    )
    assert modal_here.ups == []
    assert chosen_blender() == LiveBlender(port=9001)


def test_start_for_a_scene_that_is_no_file_starts_nothing(
    modal_here: Modal, tmp_path: Path
) -> None:
    with pytest.raises(OperationError) as failure:
        workstation_tools.start(tmp_path / "no.blend")

    assert str(failure.value) == (
        f"{tmp_path / 'no.blend'} is not a file on this machine, so there is no "
        "scene to open. No workstation was started."
    )
    assert modal_here.ups == []
    assert chosen_blender() == LiveBlender(port=9001)


def test_start_that_takes_long_answers_in_time_that_it_is_starting_and_what_it_costs(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()

    starting = workstation_tools.start(wait=NO_WAIT)

    name = default_name()
    assert starting == {
        "workstation": name,
        "state": "starting",
        "gpu": None,
        "dollars_per_hour": 0.38,
        "dollars_per_hour_every_core_busy": 2.65,
        "waiting_for_a_machine": None,
        "stop": f"the tool stop_workstation, or `berd down --name {name}` in a shell",
        "next": "Call start_workstation again: the start is still under way.",
    }
    assert chosen_blender() == LiveBlender(port=9001)


def test_start_that_has_no_machine_yet_says_so_with_how_long_and_when_it_gives_up(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.without_a_machine = [5.0, 35.0]
    workstation_tools.start(gpu=True, wait=NO_WAIT)
    assert modal_here.told_of_the_wait.wait(LONG)

    starting = workstation_tools.start(gpu=True, wait=NO_WAIT)

    name = default_name()
    assert starting["state"] == "starting"
    assert starting["waiting_for_a_machine"] == {"seconds": 35}
    assert starting["next"] == (
        "Call start_workstation again: Modal has no machine with an RTX-PRO-6000 "
        f"for workstation {name} yet. The start waits for one, which costs nothing, "
        "and gives up after 10 minutes."
    )
    assert len(modal_here.ups) == 1


def test_start_without_a_gpu_that_has_no_machine_yet_names_no_card(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.without_a_machine = [20.0]
    workstation_tools.start(wait=NO_WAIT)
    assert modal_here.told_of_the_wait.wait(LONG)

    starting = workstation_tools.start(wait=NO_WAIT)

    assert starting["waiting_for_a_machine"] == {"seconds": 20}
    assert starting["next"] == (
        f"Call start_workstation again: Modal has no machine for workstation "
        f"{default_name()} yet. The start waits for one, which costs nothing, and "
        "gives up after 10 minutes."
    )


def test_seconds_a_start_has_no_machine_go_on_between_two_words_of_it(
    modal_here: Modal, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [100.0]
    monkeypatch.setattr(workstation_tools.time, "monotonic", lambda: clock[0])
    workstation_tools.note_the_wait("bert", 35.0)
    clock[0] += 4.5

    assert workstation_tools.seconds_without_a_machine("bert") == 39
    assert workstation_tools.seconds_without_a_machine("ernie") is None


def test_start_that_has_its_machine_says_no_more_that_it_waits_for_one(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.without_a_machine = [35.0, None]
    workstation_tools.start(wait=NO_WAIT)
    assert modal_here.told_of_the_wait.wait(LONG)

    starting = workstation_tools.start(wait=NO_WAIT)

    assert starting["waiting_for_a_machine"] is None
    assert starting["next"] == (
        "Call start_workstation again: the start is still under way."
    )


def test_start_after_one_that_got_no_machine_waits_anew_and_not_from_the_old_wait(
    modal_here: Modal,
) -> None:
    modal_here.without_a_machine = [600.0]
    modal_here.refuses = WorkstationError("Workstation bert never started.")
    with pytest.raises(OperationError, match="never started"):
        workstation_tools.start()
    modal_here.without_a_machine = []
    modal_here.refuses = None
    modal_here.may_start.clear()

    starting = workstation_tools.start(wait=NO_WAIT)

    assert starting["waiting_for_a_machine"] is None
    assert len(modal_here.ups) == 2


def test_stop_of_a_start_that_has_no_machine_stops_it_at_once(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.without_a_machine = [35.0]
    workstation_tools.start(wait=NO_WAIT)
    assert modal_here.told_of_the_wait.wait(LONG)
    name = default_name()

    stopped = workstation_tools.stop(wait=NO_WAIT)

    assert stopped == {"workstation": name, "state": "stopped"}
    assert modal_here.downs == [name]


def test_start_after_a_stop_of_one_that_had_no_machine_starts_anew(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.without_a_machine = [35.0]
    workstation_tools.start(wait=NO_WAIT)
    assert modal_here.told_of_the_wait.wait(LONG)

    workstation_tools.stop(wait=LONG)

    assert workstation_tools.UNDER_WAY.starts == {}
    assert workstation_tools.UNDER_WAY.without_a_machine == {}
    modal_here.without_a_machine = []
    modal_here.refuses = None
    assert workstation_tools.start()["state"] == "running"
    assert len(modal_here.ups) == 2


def test_call_during_a_start_joins_it_and_the_call_after_it_gets_the_workstation(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    first = workstation_tools.start(wait=NO_WAIT)
    second = workstation_tools.start(wait=NO_WAIT)
    modal_here.may_start.set()

    third = workstation_tools.start(wait=LONG)

    assert (first["state"], second["state"], third["state"]) == (
        "starting",
        "starting",
        "running",
    )
    assert len(modal_here.ups) == 1
    assert workstation_tools.UNDER_WAY.starts == {}
    assert chosen_blender() == WorkstationBlender(default_name(), APP_NAME)


@pytest.mark.parametrize(
    ("refusal", "said"),
    [
        (
            WorkstationError("Blender did not open its window in workstation bert."),
            "Blender did not open its window in workstation bert.",
        ),
        (
            InvalidError("Invalid Sandbox name.\n\nNames cannot be App ids."),
            "Invalid Sandbox name. Names cannot be App ids.",
        ),
        (OSError("the name cannot be kept"), "the name cannot be kept"),
    ],
)
def test_start_that_fails_says_why_on_one_line_and_the_next_call_tries_again(
    modal_here: Modal, refusal: Exception, said: str
) -> None:
    modal_here.refuses = refusal

    with pytest.raises(OperationError) as failure:
        workstation_tools.start()

    assert str(failure.value) == said
    assert chosen_blender() == LiveBlender(port=9001)
    modal_here.refuses = None
    assert workstation_tools.start()["state"] == "running"
    assert len(modal_here.ups) == 2


def test_start_without_a_modal_token_says_how_the_tools_get_one(
    modal_here: Modal,
) -> None:
    modal_here.refuses = AuthError("Token missing.\nCould not authenticate client.")

    with pytest.raises(OperationError) as failure:
        workstation_tools.start()

    assert str(failure.value) == NO_TOKEN


@pytest.mark.parametrize("tool", ["start_workstation", "stop_workstation"])
def test_tool_without_a_modal_token_makes_no_name_and_says_the_one_line_of_the_token(
    modal_here: Modal,
    machine_name_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
) -> None:
    monkeypatch.setattr(workstation, "token_found", token_found)

    with pytest.raises(ToolError) as failure:
        asyncio.run(mcp_server.server.call_tool(tool, {}))

    assert str(failure.value) == f"Error executing tool {tool}: {NO_TOKEN}"
    assert (modal_here.ups, modal_here.downs) == ([], [])
    assert not machine_name_file.exists()
    assert not machine_name_file.parent.exists()
    assert workstation_tools.UNDER_WAY.starts == {}


def test_stop_stops_the_workstation_and_the_tools_use_the_blender_of_the_machine_again(
    modal_here: Modal,
) -> None:
    workstation_tools.start()

    stopped = workstation_tools.stop()

    name = default_name()
    assert stopped == {"workstation": name, "state": "stopped"}
    assert modal_here.downs == [name]
    assert modal_here.running == set()
    assert chosen_blender() == LiveBlender(port=9001)


def test_stop_without_a_workstation_says_that_none_runs(modal_here: Modal) -> None:
    assert workstation_tools.stop() == {
        "workstation": default_name(),
        "state": "not running",
    }


def test_stop_during_a_start_that_ends_in_time_waits_for_it_and_stops_what_started(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    workstation_tools.start(wait=NO_WAIT)
    threading.Timer(0.2, modal_here.may_start.set).start()

    stopped = workstation_tools.stop(wait=LONG)

    assert stopped["state"] == "stopped"
    assert modal_here.running == set()


def test_stop_during_a_start_that_does_not_end_in_time_says_that_it_may_still_run(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    workstation_tools.start(wait=NO_WAIT)
    name = default_name()

    answer = workstation_tools.stop(wait=NO_WAIT)

    assert answer["state"] == "starting"
    assert answer["next"] == (
        "Call stop_workstation again: the start was told to stop and has not ended "
        "yet, so the workstation may still start or run."
    )
    assert answer["stop"] == (
        f"the tool stop_workstation, or `berd down --name {name}` in a shell"
    )
    assert modal_here.downs == [name]
    assert workstation_tools.UNDER_WAY.ended[name].is_set()


def test_stop_that_stopped_the_workstation_says_so_though_the_start_has_not_ended(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    workstation_tools.start(wait=NO_WAIT)
    name = default_name()
    modal_here.running.add(name)

    stopped = workstation_tools.stop(wait=NO_WAIT)

    assert stopped == {"workstation": name, "state": "stopped"}
    assert modal_here.downs == [name]


def test_stop_during_a_start_tells_the_start_to_end_and_says_stopped_once_it_has(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.ends_when_told = True
    workstation_tools.start(wait=NO_WAIT)
    threading.Timer(0.2, modal_here.may_start.set).start()
    name = default_name()

    stopped = workstation_tools.stop(wait=LONG)

    assert stopped == {"workstation": name, "state": "stopped"}
    assert modal_here.running == set()
    assert modal_here.downs == [name]
    assert workstation_tools.UNDER_WAY.starts == {}
    assert workstation_tools.UNDER_WAY.ended == {}


MAY_STILL_RUN = MayStillRunError(
    "The start was stopped. The workstation may still start or run, and then it costs."
)


@pytest.mark.parametrize("gpu", [False, True])
def test_stop_of_a_start_that_ends_with_a_workstation_that_may_still_run_says_so(
    modal_here: Modal, gpu: bool
) -> None:
    modal_here.may_start.clear()
    modal_here.refuses = MAY_STILL_RUN
    workstation_tools.start(gpu=gpu, wait=NO_WAIT)
    threading.Timer(0.2, modal_here.may_start.set).start()
    name = default_name()

    answer = workstation_tools.stop(wait=LONG)

    assert answer == {
        "workstation": name,
        "state": "starting",
        "gpu": "RTX-PRO-6000" if gpu else None,
        "dollars_per_hour": 3.16 if gpu else 0.38,
        "dollars_per_hour_every_core_busy": 3.91 if gpu else 2.65,
        "waiting_for_a_machine": None,
        "stop": f"the tool stop_workstation, or `berd down --name {name}` in a shell",
        "next": (
            "Call stop_workstation again in a minute: the start has ended, but "
            "Modal has not said that its workstation was stopped, so the "
            "workstation may still start or run, and then it costs. The next call "
            "stops it if it is there. One that starts later ends by itself after "
            "10 minutes with nothing connected."
        ),
    }
    assert modal_here.downs == [name]
    assert workstation_tools.UNDER_WAY.starts == {}


def test_stop_after_a_start_that_may_have_left_its_workstation_stops_it_once_it_is_there(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.refuses = MAY_STILL_RUN
    workstation_tools.start(wait=NO_WAIT)
    modal_here.may_start.set()
    name = default_name()
    first = workstation_tools.stop(wait=LONG)
    modal_here.running.add(name)

    second = workstation_tools.stop(wait=LONG)
    third = workstation_tools.stop(wait=LONG)

    assert first["state"] == "starting"
    assert second == {"workstation": name, "state": "stopped"}
    assert third == {"workstation": name, "state": "not running"}
    assert modal_here.downs == [name, name, name]


def test_stop_that_stopped_the_workstation_says_so_though_the_start_says_it_may_run(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.refuses = MAY_STILL_RUN
    workstation_tools.start(wait=NO_WAIT)
    name = default_name()
    modal_here.running.add(name)
    threading.Timer(0.2, modal_here.may_start.set).start()

    stopped = workstation_tools.stop(wait=LONG)

    assert stopped == {"workstation": name, "state": "stopped"}
    assert modal_here.downs == [name]


def test_start_hands_the_start_what_tells_it_to_end(modal_here: Modal) -> None:
    modal_here.may_start.clear()
    modal_here.ends_when_told = True
    workstation_tools.start(wait=NO_WAIT)
    workstation_tools.UNDER_WAY.ended[default_name()].set()
    modal_here.may_start.set()

    with pytest.raises(OperationError) as failure:
        workstation_tools.start(wait=LONG)

    assert str(failure.value) == (
        f"The start of workstation {default_name()} was stopped."
    )
    assert modal_here.running == set()


def test_stop_after_a_start_that_failed_still_looks_for_the_workstation(
    modal_here: Modal,
) -> None:
    modal_here.may_start.clear()
    modal_here.refuses = WorkstationError("It ended.")
    workstation_tools.start(wait=NO_WAIT)
    modal_here.may_start.set()

    assert workstation_tools.stop(wait=LONG)["state"] == "not running"
    assert modal_here.downs == [default_name()]


def test_tools_take_the_workstation_the_setting_names(
    modal_here: Modal, monkeypatch: pytest.MonkeyPatch, machine_name_file: Path
) -> None:
    monkeypatch.setenv(WORKSTATION_VARIABLE, "of-the-setting")

    started = workstation_tools.start()
    stopped = workstation_tools.stop()

    assert (started["workstation"], stopped["workstation"]) == (
        "of-the-setting",
        "of-the-setting",
    )
    assert not machine_name_file.exists()


def test_server_that_was_given_a_workstation_keeps_it_after_a_stop(
    modal_here: Modal,
) -> None:
    use_workstation("of-the-option", for_good=True)

    started = workstation_tools.start()
    stopped = workstation_tools.stop()

    assert modal_here.ups == [("of-the-option", "scenes")]
    assert started["workstation"] == stopped["workstation"] == "of-the-option"
    assert chosen_blender() == WorkstationBlender("of-the-option", APP_NAME)


def test_tools_of_the_server_start_and_stop_the_workstation(
    modal_here: Modal, tmp_path: Path
) -> None:
    scene = tmp_path / "launch.blend"
    scene.write_bytes(b"a scene")

    started = answer_of("start_workstation", scene=str(scene))
    again = answer_of("start_workstation")
    stopped = answer_of("stop_workstation")

    name = default_name()
    assert started["state"] == again["state"] == "running"
    assert started["scene"]["file"] == "/root/scenes/launch.blend"
    assert "scene" not in again
    assert modal_here.scenes == [(name, scene, None)]
    assert stopped == {"workstation": name, "state": "stopped"}


def test_tool_takes_the_folder_of_the_project_and_reads_both_paths_from_the_home_folder(
    modal_here: Modal, film: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(film.parent))

    started = answer_of(
        "start_workstation", scene="~/film/shots/launch.blend", project="~/film"
    )

    assert started["state"] == "running"
    assert modal_here.scenes == [
        (default_name(), film / "shots" / "launch.blend", film)
    ]


def test_tool_that_cannot_start_a_workstation_says_why(modal_here: Modal) -> None:
    modal_here.refuses = WorkstationError("Workstation bert ended before it was ready.")

    with pytest.raises(ToolError) as failure:
        asyncio.run(mcp_server.server.call_tool("start_workstation", {}))

    assert str(failure.value) == (
        "Error executing tool start_workstation: Workstation bert ended before it "
        "was ready."
    )


@pytest.mark.parametrize(
    ("tool", "arguments", "also"),
    [
        ("look", {"mode": "viewport"}, ""),
        ("run_python", {"code": "result = {}"}, ""),
        (
            "save_snapshot",
            {},
            " A snapshot of a scene file needs no Blender that is open: pass the "
            "file to save_snapshot as scene.",
        ),
    ],
)
def test_tool_without_a_blender_on_the_machine_names_the_tool_that_starts_one(
    modal_here: Modal,
    unused_port: int,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, str],
    also: str,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(PORT_VARIABLE, str(unused_port))
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path))

    with pytest.raises(ToolError) as failure:
        asyncio.run(mcp_server.server.call_tool(tool, arguments))

    told = str(failure.value)
    assert f"No Blender is listening on 127.0.0.1:{unused_port}." in told
    assert told.endswith(
        " On a machine with no Blender to open, the tool start_workstation starts "
        f"one on Modal, which costs money while it runs.{also}"
    )
    assert modal_here.ups == []


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("look", {"mode": "viewport"}), ("run_python", {"code": "result = {}"})],
)
def test_tool_whose_workstation_has_ended_says_that_its_scene_is_gone(
    modal_here: Modal,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, str],
) -> None:
    workstation_tools.start()
    monkeypatch.setattr(workstation_blender, "running", lambda *_: None)

    with pytest.raises(ToolError) as failure:
        asyncio.run(mcp_server.server.call_tool(tool, arguments))

    assert str(failure.value) == (
        f"Error executing tool {tool}: No workstation named {default_name()} is "
        f"running. Start it with `berd up --name {default_name()}`. The tool "
        "start_workstation starts it again, with Blender's default scene: what was "
        "open in it is gone."
    )


def test_what_the_tools_say_an_hour_costs_is_the_price_of_the_size_they_start() -> None:
    assert workstation_tools.dollars_an_hour() == 0.38
    assert workstation_tools.dollars_an_hour_every_core_busy() == 2.65
    assert workstation_tools.dollars_an_hour(gpu=True) == 3.16
    assert workstation_tools.dollars_an_hour_every_core_busy(gpu=True) == 3.91
    assert (workstation.CPU_CORES, workstation.MEMORY_MIB) == (2, 4096)
    assert (
        "$0.38 to $2.65 an hour, $3.16 to $3.91 with gpu, until stop_workstation"
        in mcp_server.START_WORKSTATION_DESCRIPTION
    )
    assert "ends after 10 idle minutes" in mcp_server.START_WORKSTATION_DESCRIPTION
    assert (
        "gpu: a GPU draws its looks. Only when the user asked for one."
        in mcp_server.START_WORKSTATION_DESCRIPTION
    )
