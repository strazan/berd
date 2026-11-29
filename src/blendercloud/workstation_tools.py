import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as NotDoneYet
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import modal
from modal.exception import AuthError

from blendercloud import workstation
from blendercloud.backends.modal_prices import (
    sandbox_hour,
    sandbox_hour_every_core_busy,
)
from blendercloud.core.modal_sign_in import not_signed_in
from blendercloud.operations import OperationError
from blendercloud.workstation import (
    CPU_CORES,
    GPU,
    IDLE,
    MEMORY_MIB,
    MayStillRunError,
    StartEndedError,
    WorkstationError,
    default_name,
    in_the_background,
    one_line,
    waits_for_a_machine,
)
from blendercloud.workstation_blender import (
    let_go_of_the_workstation,
    open_scene,
    use_workstation,
    workstation_of_this_process,
)

WAIT_SECONDS = 45.0
STARTING = "starting"
STARTED = "started"
STOPPED = "stopped"
MAY_STILL_RUN = "may still run"
FAILED = "failed"
START_TOOL = "start_workstation"
STOP_TOOL = "stop_workstation"


@dataclass
class UnderWay:
    lock: threading.Lock = field(default_factory=threading.Lock)
    starts: dict[str, Future[dict[str, Any]]] = field(default_factory=dict)
    with_a_gpu: set[str] = field(default_factory=set)
    without_a_machine: dict[str, tuple[float, float]] = field(default_factory=dict)
    ended: dict[str, threading.Event] = field(default_factory=dict)


UNDER_WAY = UnderWay()


def name_for_the_tools() -> str:
    return workstation_of_this_process() or default_name()


def dollars_an_hour(gpu: bool = False) -> float:
    return round(sandbox_hour(CPU_CORES, MEMORY_MIB, GPU if gpu else None), 2)


def dollars_an_hour_every_core_busy(gpu: bool = False) -> float:
    busy = sandbox_hour_every_core_busy(CPU_CORES, MEMORY_MIB, GPU if gpu else None)
    return round(busy, 2)


def dollars_an_hour_from_rest_to_every_core_busy(gpu: bool = False) -> str:
    return f"${dollars_an_hour(gpu):.2f} to ${dollars_an_hour_every_core_busy(gpu):.2f}"


def way_to_stop(name: str) -> str:
    return f"the tool {STOP_TOOL}, or `bcloud down --name {name}` in a shell"


def note_the_wait(name: str, seconds: float | None) -> None:
    with UNDER_WAY.lock:
        if seconds is None:
            UNDER_WAY.without_a_machine.pop(name, None)
        else:
            UNDER_WAY.without_a_machine[name] = (seconds, time.monotonic())


def seconds_without_a_machine(name: str) -> int | None:
    with UNDER_WAY.lock:
        noted = UNDER_WAY.without_a_machine.get(name)
    if noted is None:
        return None
    seconds, at = noted
    return int(seconds + time.monotonic() - at)


def still_starting(name: str, call_again: str, gpu: bool = False) -> dict[str, Any]:
    waited = seconds_without_a_machine(name)
    if call_again == STOP_TOOL:
        under_way = (
            "the start was told to stop and has not ended yet, so the workstation "
            "may still start or run."
        )
    elif waited is None:
        under_way = "the start is still under way."
    else:
        under_way = waits_for_a_machine(name, GPU if gpu else None)
    return {
        "workstation": name,
        "state": STARTING,
        "gpu": GPU if gpu else None,
        "dollars_per_hour": dollars_an_hour(gpu),
        "dollars_per_hour_every_core_busy": dollars_an_hour_every_core_busy(gpu),
        "waiting_for_a_machine": None if waited is None else {"seconds": waited},
        "stop": way_to_stop(name),
        "next": f"Call {call_again} again: {under_way}",
    }


def may_still_start(name: str, gpu: bool = False) -> dict[str, Any]:
    return still_starting(name, STOP_TOOL, gpu) | {
        "next": (
            f"Call {STOP_TOOL} again in a minute: the start has ended, but Modal "
            "has not said that its workstation was stopped, so the workstation may "
            "still start or run, and then it costs. The next call stops it if it "
            "is there. One that starts later ends by itself after "
            f"{idle_minutes()} minutes with nothing connected."
        )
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
                    UNDER_WAY.with_a_gpu.discard(name)
                    UNDER_WAY.without_a_machine.pop(name, None)
                    UNDER_WAY.ended.pop(name, None)


def said_to_a_tool[**P, T](work: Callable[P, T]) -> Callable[P, T]:
    def tool(*arguments: P.args, **options: P.kwargs) -> T:
        try:
            return work(*arguments, **options)
        except AuthError as error:
            raise OperationError(not_signed_in(error)) from error
        except (WorkstationError, modal.exception.Error, OSError) as error:
            raise OperationError(one_line(error)) from error

    return tool


@said_to_a_tool
def start(
    scene: Path | None = None,
    project: Path | None = None,
    gpu: bool = False,
    wait: float = WAIT_SECONDS,
) -> dict[str, Any]:
    name = name_for_the_tools()
    with UNDER_WAY.lock:
        if name not in UNDER_WAY.starts:
            ended = UNDER_WAY.ended[name] = threading.Event()
            UNDER_WAY.starts[name] = in_the_background(
                lambda: workstation.started(
                    name,
                    scene,
                    project,
                    open_scene,
                    gpu,
                    partial(note_the_wait, name),
                    ended,
                )
            )
            if gpu:
                UNDER_WAY.with_a_gpu.add(name)
        under_way = UNDER_WAY.starts[name]
        starts_with_a_gpu = name in UNDER_WAY.with_a_gpu
    started = outcome_of(name, under_way, wait)
    if started is None:
        return still_starting(name, START_TOOL, starts_with_a_gpu)
    if gpu and not started["gpu"]:
        started = workstation.started(name, None, None, open_scene, gpu)
    if workstation_of_this_process() != name:
        use_workstation(name)
    return started | {"stop": way_to_stop(name)}


def end_of(name: str, start: Future[dict[str, Any]], wait: float) -> str:
    try:
        started = outcome_of(name, start, wait)
    except MayStillRunError:
        return MAY_STILL_RUN
    except StartEndedError:
        return STOPPED
    except Exception:
        return FAILED
    return STARTING if started is None else STARTED


@said_to_a_tool
def stop(wait: float = WAIT_SECONDS) -> dict[str, Any]:
    name = name_for_the_tools()
    with UNDER_WAY.lock:
        under_way = UNDER_WAY.starts.get(name)
        starts_with_a_gpu = name in UNDER_WAY.with_a_gpu
        ended = UNDER_WAY.ended.get(name)
    if ended is not None:
        ended.set()
    stopped = workstation.down(name)
    if under_way is not None:
        end = end_of(name, under_way, wait)
        if stopped["state"] != STOPPED:
            if end == STARTING:
                return still_starting(name, STOP_TOOL, starts_with_a_gpu)
            if end == MAY_STILL_RUN:
                return may_still_start(name, starts_with_a_gpu)
            if end == STOPPED:
                stopped = {"workstation": name, "state": STOPPED}
            if end == STARTED:
                stopped = workstation.down(name)
    let_go_of_the_workstation()
    return stopped


def idle_minutes() -> int:
    return int(IDLE.total_seconds() // 60)
