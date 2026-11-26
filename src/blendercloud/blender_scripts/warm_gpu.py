import runpy
import sys
from pathlib import Path


def main() -> None:
    state_file = sys.argv[sys.argv.index("--") + 1]
    preview = runpy.run_path(str(Path(__file__).with_name("preview.py")))
    preview["warm_up"](state_file)


if __name__ == "__main__":
    main()
