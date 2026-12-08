#!/usr/bin/env python3
"""Minimal 35-line Protocol Pack receive CLI template."""

import argparse
import json
from pathlib import Path
import sys

PLATFORM_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PLATFORM_ROOT))

from core.contracts import append_event, write_artifacts, write_summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    out_dir = Path(args.out)
    capture = manifest["capture"]

    append_event(out_dir, "receive", f"模板协议包已收到输入：{capture['label']} ({capture['size']} bytes)")
    write_artifacts(out_dir, [])
    write_summary(
        out_dir,
        run_id=manifest["run_id"],
        protocol=manifest["protocol"],
        status="completed",
        input_sha256=capture["sha256"],
        metrics={"input_bytes": capture["size"], "sample_rate_hz": capture.get("sample_rate_hz")},
        message="模板协议包执行完成（请替换为实际 MATLAB / Python / C++ 分析脚本）。",
        protocol_data={"note": "在此放入协议专有字段（如 bursts / hops / frames / packets）"},
    )


if __name__ == "__main__":
    main()
