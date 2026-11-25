import os
from pathlib import Path

import pytest

import fetch_blender

BLENDER_OVERRIDE_VARIABLE = "BLENDERCLOUD_BLENDER"


@pytest.fixture(scope="session")
def blender_version() -> str:
    return fetch_blender.pinned_version()


@pytest.fixture(scope="session")
def blender() -> Path:
    override = os.environ.get(BLENDER_OVERRIDE_VARIABLE)
    executable = Path(override) if override else fetch_blender.pinned_build().executable
    if not executable.is_file():
        pytest.fail(
            f"No Blender at {executable}. Run `uv run python scripts/fetch_blender.py` "
            f"or point {BLENDER_OVERRIDE_VARIABLE} at a Blender executable."
        )
    return executable
