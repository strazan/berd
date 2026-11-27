import itertools
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE = REPO_ROOT / "src" / "blendercloud" / "blender_scripts" / "kernel_features.py"
SCENARIO = Path(__file__).resolve().parent / "blender_scripts"
SCENARIO /= "kernel_features_scenario.py"
MARKER = "kernel-features-of "
ASKED = re.compile(r"\| Use (.+) (True|False)$")
# What Cycles logs for the features it asks its kernels for, by our name for each.
LOGGED_AS = {
    "motion_blur": "Object Motion",
    "ray_tracing": "Shader Raytrace",
    "caustics": "MNEE",
    "thick_hair": "Hair",
    "ribbon_hair": "Hair",
    "point_clouds": "Pointclouds",
}
ON_METAL = ["motion_blur", "ray_tracing", "caustics"]
# What features_of must find in each file the scenario builds, on OptiX.
FILES = {
    "plain": [],
    "motion_blur": ["motion_blur"],
    "motion_blur_off_in_the_view_layer": [],
    "ambient_occlusion_node": ["ray_tracing"],
    "bevel_node": ["ray_tracing"],
    "raycast_node": ["ray_tracing"],
    "node_that_is_not_linked": ["ray_tracing"],
    "node_in_a_group": ["ray_tracing"],
    "node_in_the_world": ["ray_tracing"],
    "node_in_a_light": ["ray_tracing"],
    "caster_without_a_light": [],
    "caustics": ["caustics"],
    "caustics_without_a_caster": [],
    "caustics_without_a_receiver": [],
    "caustics_of_the_world": ["caustics"],
    "hair_as_ribbons": ["thick_hair", "ribbon_hair"],
    "hair_as_curves": ["thick_hair"],
    "hair_as_linear_curves": ["thick_hair"],
    "hair_of_the_poly_type_in_a_scene_of_ribbons": ["thick_hair", "ribbon_hair"],
    "hair_of_particles": ["ribbon_hair"],
    "hair_of_particles_as_curves": ["thick_hair"],
    "point_cloud": ["point_clouds"],
}
COMBINATIONS = [
    list(chosen)
    for size in range(len(LOGGED_AS) + 1)
    for chosen in itertools.combinations(LOGGED_AS, size)
]


@dataclass(frozen=True)
class Renders:
    found: dict[str, dict[str, list[str]]]
    asked: dict[str, set[str]]
    strands: dict[str, list[int]]
    points: list[int]


def logged_as(features: list[str]) -> set[str]:
    return {LOGGED_AS[feature] for feature in features}


def asked_by_cycles(log: str) -> dict[str, set[str]]:
    kernels = set(LOGGED_AS.values())
    asked: dict[str, dict[str, bool]] = {}
    for line in log.splitlines():
        if line.startswith(MARKER):
            asked[line.removeprefix(MARKER)] = {}
        elif asked and (flag := ASKED.search(line)) and flag[1] in kernels:
            *_, of_this_render = asked.values()
            assert flag[1] not in of_this_render, "Cycles asked twice in one render."
            of_this_render[flag[1]] = flag[2] == "True"
    assert all(kernels == set(flags) for flags in asked.values()), log
    return {
        name: {flag for flag in kernels if flags[flag]} for name, flags in asked.items()
    }


@pytest.fixture(scope="module")
def renders(blender: Path, tmp_path_factory: pytest.TempPathFactory) -> Renders:
    folder = tmp_path_factory.mktemp("kernel-features")
    case_file, report_file = folder / "case.json", folder / "report.json"
    case = {
        "source": str(SOURCE),
        "features": list(LOGGED_AS),
        "combinations": COMBINATIONS,
        "report": str(report_file),
    }
    case_file.write_text(json.dumps(case))
    completed = subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--log-level",
            "info",
            "--log",
            "cycles.*",
            "--python",
            SCENARIO,
            "--",
            case_file,
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert report_file.is_file(), completed.stdout + completed.stderr
    report = json.loads(report_file.read_text())
    asked = asked_by_cycles(completed.stdout)
    return Renders(report["files"], asked, report["strands"], report["points"])


@pytest.mark.parametrize(("file", "on_optix"), FILES.items())
def test_features_of_a_file_are_those_its_backend_compiles_kernels_for(
    renders: Renders, file: str, on_optix: list[str]
) -> None:
    on_metal = [feature for feature in on_optix if feature in ON_METAL]

    assert renders.found[file] == {"OPTIX": on_optix, "METAL": on_metal, "CUDA": []}


@pytest.mark.parametrize("file", FILES)
def test_features_of_a_file_miss_nothing_cycles_asks_its_kernels_for(
    renders: Renders, file: str
) -> None:
    assert renders.asked[file] <= logged_as(renders.found[file]["OPTIX"])


def test_cycles_asks_for_other_kernels_in_a_file_with_each_feature(
    renders: Renders,
) -> None:
    asked = {file: renders.asked[file] for file in FILES}

    assert asked["plain"] == set()
    assert asked["node_that_is_not_linked"] == set()
    del asked["node_that_is_not_linked"]
    assert asked == {file: logged_as(FILES[file]) for file in asked}


def test_scene_with_a_combination_of_features_makes_cycles_ask_for_exactly_those(
    renders: Renders,
) -> None:
    asked = {
        json.dumps(combination): logged_as(combination) for combination in COMBINATIONS
    }

    assert len(COMBINATIONS) == 64
    assert {name: renders.asked[name] for name in asked} == asked


def test_scene_with_hair_and_point_clouds_has_a_strand_of_each_hair_and_a_point(
    renders: Renders,
) -> None:
    assert renders.strands == {"Hair": [4], "Hair.001": [4]}
    assert renders.points == [1]
