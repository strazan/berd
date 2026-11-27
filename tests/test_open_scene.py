import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from blendercloud.workstation_blender import OPEN_SCENE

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
            str(OPEN_SCENE),
            folder,
            report,
        ],
        check=True,
        capture_output=True,
        timeout=BLENDER_SECONDS,
    )
    return json.loads(report.read_text())


def test_file_of_a_sequence_at_a_frame_is_the_one_blender_takes(sequences: Any) -> None:
    assert sequences["differ"] == []
    assert sequences["checked"] == 10 * 9 * 18


def test_files_of_a_sequence_are_the_ones_the_frames_of_the_scene_use(
    sequences: Any,
) -> None:
    assert sequences["of_sequences"] == [
        "bump2.png",
        "bump3.png",
        "bump4.png",
        "grain_00.png",
        "grain_01.png",
        "grain_02.png",
        "plate_0101.png",
        "plate_0102.png",
        "plate_0103.png",
        "sky.0011.exr",
        "sky.0012.exr",
        "wall_0002.png",
        "wall_0003.png",
        "wall_0004.png",
    ]


def test_scene_names_the_files_of_its_sequences_that_are_not_there(
    sequences: Any,
) -> None:
    assert sequences["not_there"] == [
        "bump1.png",
        "bump2.png",
        "bump3.png",
        "bump4.png",
        "grain_00.png",
        "grain_01.png",
        "grain_02.png",
        "plate_0100.png",
        "plate_0101.png",
        "plate_0103.png",
        "sky.0010.exr",
        "sky.0011.exr",
        "sky.0012.exr",
        "still_0001.png",
        "wall_0001.png",
        "wall_0003.png",
        "wall_0004.png",
    ]
