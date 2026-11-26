import json
import sys
import traceback


def run_and_print(code: str, marker: str) -> None:
    namespace: dict[str, object] = {"result": {}}
    try:
        exec(code, namespace)
        result = namespace["result"]
        if not isinstance(result, dict):
            raise TypeError(f"`result` must be a dict, not {type(result).__name__}.")
        answer = json.dumps({"status": "ok", "result": result})
    except Exception:
        answer = json.dumps({"status": "error", "message": traceback.format_exc()})
    sys.stdout.write(f"\n{marker}{answer}\n")
