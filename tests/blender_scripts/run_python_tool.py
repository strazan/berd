import contextlib
import io
import json
import sys
from pathlib import Path


def main() -> None:
    case = json.loads(Path(sys.argv[-1]).read_text())
    calls = []
    for code in case["snippets"]:
        namespace: dict[str, object] = {}
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            exec(code, namespace)
        calls.append({"printed": printed.getvalue(), "result": namespace.get("result")})
    Path(case["report"]).write_text(json.dumps(calls))


if __name__ == "__main__":
    main()
