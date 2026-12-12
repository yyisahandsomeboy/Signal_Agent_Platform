"""Read-only CLI adapter for an optional external coding catalogue."""
import json
import os
from pathlib import Path
import subprocess

from .paths import scientific_python


def query_catalog(body):
    entry = os.environ.get("SIGNAL_LDPC_CATALOG")
    if not entry or not Path(entry).is_file():
        raise ValueError("Configure SIGNAL_LDPC_CATALOG with the catalogue CLI path")
    args = [scientific_python(), "-B", entry, "query", "--json"]
    for param in ("n", "k"):
        number = body.get(param)
        if param == "k" and number is None:
            continue
        if type(number) is not int or not 0 < number <= 10000000:
            raise ValueError(f"Invalid {param}")
        args.extend(["--" + param, str(number)])
    if body.get("family"):
        args.extend(["--family", str(body["family"])])
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Catalogue query timed out") from exc
    if result.returncode:
        raise ValueError("Catalogue query failed. Verify dimensions, family and catalogue dependencies.")
    answer = json.loads(result.stdout)
    # Bound model context and preserve conditional candidates separately.
    for name in ("direct", "conditional", "groups"):
        rows = answer.get(name, [])
        answer[name + "_count"] = len(rows)
        answer[name] = rows[:20]
    answer["source"] = Path(entry).name
    answer["verified_against_capture"] = False
    return answer
