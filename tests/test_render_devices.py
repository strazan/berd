import json
import shlex
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from blendercloud.core.job import (
    NO_GPU,
    Chunk,
    JobSpec,
    RenderedOn,
    devices_prefix,
    rendered_on,
    spec_key,
)
from blendercloud.core.local_storage import LocalFolderStorage
from blendercloud.core.storage import Storage
from blendercloud.worker.render_chunk import render_chunk, scene_key

JOB_ID = "3f9a1c0b77e2"
SNAPSHOT_ID = "launch-20261125"
BLENDER_TIMEOUT_SECONDS = 120
FAKED_DEVICES = Path(__file__).resolve().parent / "blender_scripts" / "faked_devices"
MACHINE_VARIABLE = "BLENDERCLOUD_TEST_MACHINE"
METAL_GPU = ("Metal GPU of the tests", "METAL", "METAL_GPU of the tests")
OPTIX_GPU = ("NVIDIA GPU of the tests", "OPTIX", "CUDA_GPU of the tests_OptiX")
CUDA_GPU = ("NVIDIA GPU of the tests", "CUDA", "CUDA_GPU of the tests")
SECOND_OPTIX_GPU = (
    "Second NVIDIA GPU of the tests",
    "OPTIX",
    "CUDA_second GPU of the tests_OptiX",
)
CPU = ("CPU of the tests", "CPU", "CPU")
LIST_THE_GPUS_AND_SAVE = """
import bpy

bpy.context.preferences.addons["cycles"].preferences.refresh_devices()
bpy.ops.wm.save_userpref()
"""

Device = tuple[str, str, str]
Saved = dict[str, Any]


@dataclass(frozen=True)
class Machine:
    blender: Path
    preferences: Path
    seen: Path

    def given_to_cycles(self) -> list[dict[str, Any]]:
        return [json.loads(render) for render in self.seen.read_text().splitlines()]


def used(device: Device) -> list[str | bool]:
    return [*device[:2], True]


def unused(device: Device) -> list[str | bool]:
    return [*device[:2], False]


@pytest.fixture
def machine(blender: Path, tmp_path: Path) -> Callable[..., Machine]:
    def machine_with(*gpus: Device, saved: Saved | None = None) -> Machine:
        preferences, seen = tmp_path / "preferences", tmp_path / "seen.jsonl"
        described = {"gpus": gpus, "saved": saved, "seen": str(seen)}
        settings = {
            "BLENDER_SYSTEM_SCRIPTS": str(FAKED_DEVICES),
            "BLENDER_USER_RESOURCES": str(preferences),
            MACHINE_VARIABLE: json.dumps(described),
        }
        exports = "".join(
            f"export {name}={shlex.quote(value)}\n" for name, value in settings.items()
        )
        stand_in = tmp_path / "blender-of-the-machine"
        stand_in.write_text(
            f'#!/bin/sh\n{exports}exec {shlex.quote(str(blender))} "$@"\n'
        )
        stand_in.chmod(0o755)
        preferences.mkdir()
        return Machine(stand_in, preferences, seen)

    return machine_with


@pytest.fixture
def storage(tmp_path: Path, gpu_scene_file: Path, blender_version: str) -> Storage:
    storage = LocalFolderStorage(tmp_path / "storage")
    storage.put_file(scene_key(SNAPSHOT_ID), gpu_scene_file)
    spec = JobSpec(
        snapshot_id=SNAPSHOT_ID,
        blender_version=blender_version,
        frame_start=1,
        frame_end=4,
        frame_rate=24,
    )
    storage.put(spec_key(JOB_ID), spec.to_json().encode())
    return storage


def device_records(storage: Storage) -> list[RenderedOn]:
    records = [stored.key for stored in storage.list(devices_prefix(JOB_ID))]
    return rendered_on(JOB_ID, records, storage.get)


def files_in(folder: Path) -> dict[Path, tuple[bytes, int]]:
    return {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_gpu_of_a_mac_that_no_preferences_list_yet_is_listed_and_used(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    mac = machine(METAL_GPU, saved={"compute_device_type": "METAL", "devices": []})

    render_chunk(storage, JOB_ID, Chunk(1, 2), blender=mac.blender)

    given = {
        "compute_device_type": "METAL",
        "devices": [used(METAL_GPU), unused(CPU)],
        "asked_for": ["METAL"],
    }
    assert mac.given_to_cycles() == [given, given]


def test_gpu_of_a_mac_is_used_with_metal_where_the_preferences_select_no_backend(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    mac = machine(METAL_GPU)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=mac.blender)

    (given,) = mac.given_to_cycles()
    assert given["compute_device_type"] == "METAL"
    assert given["devices"] == [unused(CPU), used(METAL_GPU)]


def test_nvidia_gpu_is_used_with_optix_where_optix_lists_it(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    linux = machine(CUDA_GPU, OPTIX_GPU)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=linux.blender)

    (given,) = linux.given_to_cycles()
    assert given["compute_device_type"] == "OPTIX"
    assert given["devices"] == [unused(CPU), used(OPTIX_GPU)]
    assert "CUDA" not in given["asked_for"]


def test_nvidia_gpu_is_used_with_cuda_where_optix_lists_none(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    linux = machine(CUDA_GPU)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=linux.blender)

    (given,) = linux.given_to_cycles()
    assert given["compute_device_type"] == "CUDA"
    assert given["devices"] == [unused(CPU), used(CUDA_GPU)]


def test_gpu_scene_renders_on_the_cpu_of_a_machine_without_a_gpu_and_says_so(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    without_a_gpu = machine()

    rendered = render_chunk(storage, JOB_ID, Chunk(1, 2), blender=without_a_gpu.blender)

    assert rendered == [1, 2]
    (record,) = device_records(storage)
    (device,) = record.devices
    assert device.type == "CPU"
    assert record == RenderedOn(1, 2, "GPU", [device], NO_GPU)
    (given, _) = without_a_gpu.given_to_cycles()
    assert (given["compute_device_type"], given["devices"]) == ("NONE", [unused(CPU)])


def test_record_tells_what_cycles_rendered_on_and_not_what_was_enabled(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    lists_a_gpu_cycles_does_not_find = machine(OPTIX_GPU)

    render_chunk(
        storage, JOB_ID, Chunk(1, 1), blender=lists_a_gpu_cycles_does_not_find.blender
    )

    (given,) = lists_a_gpu_cycles_does_not_find.given_to_cycles()
    assert given["devices"] == [unused(CPU), used(OPTIX_GPU)]
    (record,) = device_records(storage)
    assert [device.type for device in record.devices] == ["CPU"]
    assert record.note == NO_GPU


def test_scene_on_the_cpu_makes_blender_list_no_device(
    storage: Storage, scene_file: Path, machine: Callable[..., Machine]
) -> None:
    storage.put_file(scene_key(SNAPSHOT_ID), scene_file)
    linux = machine(CUDA_GPU, OPTIX_GPU)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=linux.blender)

    assert linux.given_to_cycles() == [
        {"compute_device_type": "NONE", "devices": [], "asked_for": []}
    ]
    (record,) = device_records(storage)
    assert (record.scene_device, record.note) == ("CPU", None)


def test_gpu_the_preferences_use_already_stays_as_the_user_set_it(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    saved = {"compute_device_type": "CUDA", "devices": [[*CUDA_GPU, True]]}
    linux = machine(CUDA_GPU, OPTIX_GPU, saved=saved)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=linux.blender)

    assert linux.given_to_cycles() == [
        {
            "compute_device_type": "CUDA",
            "devices": [used(CUDA_GPU), unused(CPU)],
            "asked_for": ["CUDA"],
        }
    ]


def test_gpus_the_preferences_switched_off_are_used_and_the_cpu_stays_as_it_was(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    saved = {
        "compute_device_type": "OPTIX",
        "devices": [[*OPTIX_GPU, False], [*SECOND_OPTIX_GPU, False], [*CPU, True]],
    }
    linux = machine(CUDA_GPU, OPTIX_GPU, SECOND_OPTIX_GPU, saved=saved)

    render_chunk(storage, JOB_ID, Chunk(1, 1), blender=linux.blender)

    (given,) = linux.given_to_cycles()
    assert given["compute_device_type"] == "OPTIX"
    assert given["devices"] == [used(OPTIX_GPU), used(SECOND_OPTIX_GPU), used(CPU)]


def test_job_leaves_new_preferences_without_a_file(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    linux = machine(CUDA_GPU, OPTIX_GPU)

    render_chunk(storage, JOB_ID, Chunk(1, 2), blender=linux.blender)

    assert linux.given_to_cycles()[0]["compute_device_type"] == "OPTIX"
    assert files_in(linux.preferences) == {}


def test_job_leaves_the_saved_preferences_of_the_user_as_they_are(
    storage: Storage, machine: Callable[..., Machine]
) -> None:
    linux = machine(CUDA_GPU, OPTIX_GPU)
    subprocess.run(
        [linux.blender, "--background", "--python-expr", LIST_THE_GPUS_AND_SAVE],
        check=True,
        capture_output=True,
        timeout=BLENDER_TIMEOUT_SECONDS,
    )
    saved = files_in(linux.preferences)

    render_chunk(storage, JOB_ID, Chunk(1, 2), blender=linux.blender)

    (given, _) = linux.given_to_cycles()
    assert given["compute_device_type"] == "OPTIX"
    assert [path.name for path in saved] == ["userpref.blend"]
    assert files_in(linux.preferences) == saved
