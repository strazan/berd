import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from blendercloud.workstation_blender import OPEN_SCENE, SEQUENCE_FILES

SCENARIO = Path(__file__).resolve().parent / "blender_scripts" / "sequence_scenario.py"
BLENDER_SECONDS = 120


@pytest.fixture(scope="module")
def sequences(blender: Path, tmp_path_factory: pytest.TempPathFactory) -> Any:
    folder = tmp_path_factory.mktemp("sequences")
    report = folder / "report.json"
    subprocess.run(
        [
            blender,
            "--background",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "--python",
            SCENARIO,
            "--",
            str(SEQUENCE_FILES),
            str(OPEN_SCENE),
            folder,
            report,
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_SECONDS,
    )
    return json.loads(report.read_text())


OF_SEQUENCES = [
    "library/plates/linked_02.png",
    "library/plates/linked_03.png",
    "library/plates/linked_04.png",
    "plates/bump2.png",
    "plates/bump3.png",
    "plates/bump4.png",
    "plates/cloud_a2.png",
    "plates/cloud_a3.png",
    "plates/cloud_a4.png",
    "plates/gobo_2.png",
    "plates/gobo_3.png",
    "plates/gobo_4.png",
    "plates/grain_00.png",
    "plates/grain_01.png",
    "plates/grain_02.png",
    "plates/plate_0101.png",
    "plates/plate_0102.png",
    "plates/plate_0103.png",
    "plates/sky.0011.exr",
    "plates/sky.0012.exr",
    "plates/stroke.02.png",
    "plates/stroke.03.png",
    "plates/stroke.04.png",
    "plates/wall_0002.png",
    "plates/wall_0003.png",
    "plates/wall_0004.png",
]
PATHS_THE_SCENE_HOLDS = [
    "library/assets.blend",
    "library/plates/linked_01.png",
    "plates/bump1.png",
    "plates/cloud_a1.png",
    "plates/gobo_7.png",
    "plates/grain_01.png",
    "plates/loose_0001.png",
    "plates/picked_01.png",
    "plates/plate_0100.png",
    "plates/sky.0010.exr",
    "plates/still_0001.png",
    "plates/stroke.01.png",
    "plates/wall_0001.png",
]
THERE = [
    "library/assets.blend",
    "plates/loose_0001.png",
    "plates/plate_0102.png",
    "plates/wall_0002.png",
]


def test_file_of_a_sequence_at_a_frame_is_the_one_blender_takes(sequences: Any) -> None:
    assert sequences["differ"] == []
    assert sequences["checked"] == 12 * 9 * 18


def test_files_of_a_sequence_are_the_ones_the_frames_of_the_scene_use(
    sequences: Any,
) -> None:
    assert sequences["of_sequences"] == OF_SEQUENCES


def test_files_of_each_sequence_are_listed_under_the_path_the_scene_holds_for_it(
    sequences: Any,
) -> None:
    held = {
        "library/plates/linked_01.png": "library/plates/linked_",
        "plates/bump1.png": "plates/bump",
        "plates/cloud_a1.png": "plates/cloud_a",
        "plates/gobo_7.png": "plates/gobo_",
        "plates/grain_01.png": "plates/grain_",
        "plates/plate_0100.png": "plates/plate_",
        "plates/sky.0010.exr": "plates/sky.",
        "plates/stroke.01.png": "plates/stroke.",
        "plates/wall_0001.png": "plates/wall_",
    }

    assert sequences["sequences"] == {
        path: [file for file in OF_SEQUENCES if file.startswith(start)]
        for path, start in held.items()
    }


def test_scene_names_the_files_of_its_sequences_that_are_not_there(
    sequences: Any,
) -> None:
    used = {*OF_SEQUENCES, *PATHS_THE_SCENE_HOLDS}

    assert sequences["not_there"] == sorted(used - set(THERE))
