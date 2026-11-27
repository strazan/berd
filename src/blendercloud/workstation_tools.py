import threading
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as NotDoneYet
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import modal
from modal.exception import AuthError

from blendercloud import workstation
from blendercloud.backends.modal_prices import sandbox_hour
from blendercloud.operations import OperationError
from blendercloud.workstation import (
    CPU_CORES,
    IDLE,
    MEMORY_MIB,
    WorkstationError,
    default_name,
    one_line,
)
from blendercloud.workstation_blender import (
    let_go_of_the_workstation,
    open_scene,
    use_workstation,
    workstation_of_this_process,
)

WAIT_SECONDS = 45.0
STARTING = "starting"
START_TOOL = "start_workstation"
STOP_TOOL = "stop_workstation"
NO_TOKEN = (
    "No Modal token reaches the tools on this machine, so they cannot use a "
    "workstation. With a token in MODAL_TOKEN_ID and MODAL_TOKEN_SECRET of a shell, "
    "`bcloud setup --store-token` stores it where the tools find it; the AI client "
    "then has to start the server again."
)


@dataclass
class UnderWay:
    lock: threading.Lock = field(default_factory=threading.Lock)
    starts: dict[str, Future[dict[str, Any]]] = field(default_factory=dict)


UNDER_WAY = UnderWay()


def in_the_background(work: Callable[[], dict[str, Any]]) -> Future[dict[str, Any]]:
    outcome: Future[dict[str, Any]] = Future()

    def run() -> None:
        try:
            outcome.set_result(work())
        except BaseException as error:
            outcome.set_exception(error)

    threading.Thread(target=run, daemon=True).start()
    return outcome


def name_for_the_tools() -> str:
    return workstation_of_this_process() or default_name()


def dollars_an_hour() -> float:
    return round(sandbox_hour(CPU_CORES, MEMORY_MIB), 2)


def way_to_stop(name: str) -> str:
    return f"the tool {STOP_TOOL}, or `bcloud down --name {name}` in a shell"


def still_starting(name: str, call_again: str) -> dict[str, Any]:
    return {
        "workstation": name,
        "state": STARTING,
        "dollars_per_hour": dollars_an_hour(),
        "stop": way_to_stop(name),
        "next": f"Call {call_again} again: the start is still under way.",
    }


def outcome_of(
    name: str, start: Future[dict[str, Any]], wait: float
) -> dict[str, Any] | None:
    try:
        return start.result(timeout=wait)
    except NotDoneYet:
        return None
    finally:
        if start.done():
            with UNDER_WAY.lock:
                if UNDER_WAY.starts.get(name) is start:
                    del UNDER_WAY.starts[name]


def said_to_a_tool[**P, T](work: Callable[P, T]) -> Callable[P, T]:
    def tool(*arguments: P.args, **options: P.kwargs) -> T:
        try:
            return work(*arguments, **options)
        except AuthError as error:
            raise OperationError(f"{NO_TOKEN} Modal said: {one_line(error)}") from error
        except (WorkstationError, modal.exception.Error, OSError) as error:
            raise OperationError(one_line(error)) from error

    return tool


@said_to_a_tool
def start(
    scene: Path | None = None,
    project: Path | None = None,
    wait: float = WAIT_SECONDS,
) -> dict[str, Any]:
    name = name_for_the_tools()
    with UNDER_WAY.lock:
        if name not in UNDER_WAY.starts:
            UNDER_WAY.starts[name] = in_the_background(
                lambda: workstation.started(name, scene, project, open_scene)
            )
        under_way = UNDER_WAY.starts[name]
    started = outcome_of(name, under_way, wait)
    if started is None:
        return still_starting(name, START_TOOL)
    if workstation_of_this_process() != name:
        use_workstation(name)
    return started | {"stop": way_to_stop(name)}


@said_to_a_tool
def stop(wait: float = WAIT_SECONDS) -> dict[str, Any]:
    name = name_for_the_tools()
    with UNDER_WAY.lock:
        under_way = UNDER_WAY.starts.get(name)
    if under_way is not None:
        try:
            still_under_way = outcome_of(name, under_way, wait) is None
        except Exception:
            still_under_way = False
        if still_under_way:
            return still_starting(name, STOP_TOOL)
    stopped = workstation.down(name)
    let_go_of_the_workstation()
    return stopped


def idle_minutes() -> int:
    return int(IDLE.total_seconds() // 60)
