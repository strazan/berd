import sys

from berd import sample
from berd.blender_executable import chosen_blender
from berd.operations import summary


def main() -> None:
    print(summary(sample.rebuild(chosen_blender())), file=sys.stderr)


if __name__ == "__main__":
    main()
