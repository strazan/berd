import json
import sys
from pathlib import Path

import bpy


def main() -> None:
    addon, repository, report = sys.argv[sys.argv.index("--") + 1 :]
    preferences = bpy.context.preferences
    folders = [
        repo.directory
        for repo in preferences.extensions.repos
        if repo.module == repository
    ]
    state = {
        "enabled": f"bl_ext.{repository}.{addon}" in preferences.addons,
        "folder": str(Path(folders[0]) / addon) if folders else None,
    }
    Path(report).write_text(json.dumps(state))


if __name__ == "__main__":
    main()
