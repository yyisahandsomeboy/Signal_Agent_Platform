#!/usr/bin/env python3
"""Architecture Red-Line Audit: guarantees ZERO protocol-specific identifiers leak into core/ or sources/."""

from pathlib import Path
import re
import sys


FORBIDDEN = re.compile(r"\b(starlink|ar4ja|xidian|header_group|mcs_list|hide_mcs_starlink|uav_private)\b", re.IGNORECASE)
ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    violations = []
    for folder in ("core", "sources"):
        for py in sorted((ROOT / folder).rglob("*.py")):
            for lineno, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
                m = FORBIDDEN.search(line)
                if m:
                    violations.append(f"{py.relative_to(ROOT)}:{lineno}: matched '{m.group(0)}' -> {line.strip()}")
    if violations:
        print("DECOUPLING VIOLATIONS FOUND:", file=sys.stderr)
        for v in violations:
            print("  " + v, file=sys.stderr)
        sys.exit(1)
    print("OK: Zero protocol-specific leakage across core/ and sources/.")


if __name__ == "__main__":
    main()
