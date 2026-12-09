#!/usr/bin/env python3
"""Starlink Ku Protocol Pack Adapter (Protocol Pack #1).

Bridges the protocol-agnostic core worker (`--manifest`, `--out`, `--stage`) to
the preserved Starlink receiver_v1, research_v1, and independent judge modules
with zero degradation to original Starlink functionality.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List


PACK_DIR = Path(__file__).resolve().parent
PLATFORM_ROOT = PACK_DIR.parents[1]
for p in (str(PLATFORM_ROOT), str(PACK_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from core.contracts import append_event, atomic_write_json, read_json_optional, write_artifacts, write_summary


def _sub_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["SIGNAL_PLATFORM_ROOT"] = str(PLATFORM_ROOT)
    old_pp = env.get("PYTHONPATH", "")
    extra = f"{PACK_DIR}:{PLATFORM_ROOT}"
    env["PYTHONPATH"] = f"{extra}:{old_pp}" if old_pp else extra
    return env


def _collect_artifacts(out_dir: Path) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for rel, kind, label in (
        ("receiver/result.json", "report", "接收机完整结果 (receiver/result.json)"),
        ("receiver/frontend.json", "report", "前端同步与配置头记录"),
        ("receiver/mac_summary.json", "report", "L4->L5 解扰与 MAC 头 CRC-24 账本 (receiver/mac_summary.json)"),
        ("research/report.json", "report", "未知 MCS 研究与留出评分报告"),
        ("assessment.json", "report", "独立裁判逐比特验收报告"),
    ):
        if (out_dir / rel).is_file():
            items.append({"id": rel.replace("/", "_"), "kind": kind, "path": rel, "label": label, "mime": "application/json"})
    return items


def _stage_receive_incremental(manifest: Dict[str, Any], out_dir: Path) -> int:
    """Fast read-only checkpoint reuse from `parent_run_dir` for scoped single/multi-frame rerun."""
    run_id = manifest["run_id"]
    capture = manifest["capture"]
    options = manifest.get("options") or {}
    scope = manifest.get("scope") or {}
    parent_run_id = str(manifest["parent_run_id"])
    parent_rec = Path(manifest["parent_run_dir"]) / "receiver"
    if not parent_rec.is_dir():
        raise FileNotFoundError(f"Parent receiver checkpoint directory missing: {parent_rec}")

    rec_dir = out_dir / "receiver"
    rec_dir.mkdir(parents=True, exist_ok=True)
    scope_ids = [str(x) for x in (scope.get("ids") or [])]
    scope_set = set(scope_ids)

    selected_frames: List[Dict[str, Any]] = []
    reused_artifacts: List[str] = []
    input_level = capture.get("input_level", "raw_iq")

    if (parent_rec / "frontend.json").is_file():
        parent_meta = json.loads((parent_rec / "frontend.json").read_text(encoding="utf-8"))
        reused_artifacts.append("receiver/frontend.json")
        for idx, fr in enumerate(parent_meta.get("frames") or []):
            fid = str(fr.get("frame_id") or f"T{idx:02d}")
            if scope_set and fid not in scope_set:
                continue
            src_soft = (parent_rec / str(fr["soft_ref"])).resolve()
            if not src_soft.is_file():
                raise FileNotFoundError(f"Parent checkpoint soft grid missing: {src_soft}")
            link_name = f"reused_{fid}.cf32"
            link_path = rec_dir / link_name
            if link_path.exists() or link_path.is_symlink():
                link_path.unlink()
            os.symlink(src_soft, link_path)
            reused_artifacts.append(f"receiver/{fr['soft_ref']}")
            fr_copy = dict(fr, frame_id=fid, soft_ref=link_name)
            selected_frames.append(fr_copy)
        meta_out = {k: v for k, v in parent_meta.items() if k != "frames"}
        meta_out["frames"] = selected_frames
    elif (parent_rec / "frames").is_dir():
        input_level = "observed_frequency_grid"
        for fdir in sorted((parent_rec / "frames").iterdir()):
            if not fdir.is_dir():
                continue
            fid = fdir.name
            if scope_set and fid not in scope_set:
                continue
            fpath = fdir / "frontend.json"
            if not fpath.is_file():
                continue
            fmeta = json.loads(fpath.read_text(encoding="utf-8"))
            for fr in fmeta.get("frames") or []:
                src_soft = (fdir / str(fr["soft_ref"])).resolve()
                link_name = f"reused_{fid}.cf32"
                link_path = rec_dir / link_name
                if link_path.exists() or link_path.is_symlink():
                    link_path.unlink()
                os.symlink(src_soft, link_path)
                reused_artifacts.append(f"receiver/frames/{fid}/frontend.json")
                reused_artifacts.append(f"receiver/frames/{fid}/{fr['soft_ref']}")
                selected_frames.append(dict(fr, frame_id=fid, soft_ref=link_name))
        meta_out = {"input_layer": input_level, "frames": selected_frames}
    else:
        raise FileNotFoundError(f"No reusable frontend checkpoint found under {parent_rec}")

    if not selected_frames:
        raise ValueError(f"Scope ids {scope_ids!r} matched 0 frames in parent run {parent_run_id}")

    atomic_write_json(rec_dir / "frontend.json", meta_out)
    append_event(
        out_dir,
        "receive",
        f"复用父运行 {parent_run_id} 前端检查点，增量重算 {len(selected_frames)} 帧：{sorted(f['frame_id'] for f in selected_frames)}",
    )

    from receiver_v1.decode import finish
    from receiver_v1.mac_layer import process_receiver_dir

    hide_mcs = {int(x) for x in (options.get("hide_mcs") or [])}
    inputs_doc = {
        "sha256": capture["sha256"],
        "input_layer": input_level,
        "parent_run_id": parent_run_id,
        "scope": scope,
    }
    finish(rec_dir, inputs_doc, meta_out, hide_mcs, quiet=True)
    mac_sum = process_receiver_dir(rec_dir)

    result = read_json_optional(rec_dir / "result.json", {})
    counts = result.get("counts") or {}
    frames = result.get("frames") or []
    hdr_layer = mac_sum.get("mac_header_layer") or {}
    rec_layer = mac_sum.get("mac_record_layer") or {}

    lineage = {
        "parent_run_id": parent_run_id,
        "reused_artifacts": reused_artifacts,
        "recomputed_stages": ["decode", "mac"],
        "scope": scope,
    }
    write_artifacts(out_dir, _collect_artifacts(out_dir))
    doc = write_summary(
        out_dir,
        run_id=run_id,
        protocol="starlink_ku",
        status="completed",
        input_sha256=capture["sha256"],
        metrics={
            "input_level": input_level,
            "accepted_frames": len(frames),
            "frames": len(frames),
            "declared_words": counts.get("declared"),
            "attempted_words": counts.get("attempted"),
            "decoded_words": counts.get("decoded"),
            "mac_headers_crc24_passed": hdr_layer.get("mac_headers_crc24_passed"),
            "mac_headers_candidates": hdr_layer.get("mac_headers_candidates"),
            "records_complete": rec_layer.get("records_complete"),
            "records_with_codeword_gaps": rec_layer.get("records_with_codeword_gaps"),
            "records_declared": rec_layer.get("records_declared"),
        },
        message=(
            f"检查点增量重跑完成（复用 {parent_run_id}）：{len(frames)} 帧，"
            f"{counts.get('decoded', 0)}/{counts.get('declared', 0)} 字译码通过，"
            f"MAC 头 CRC-24 {hdr_layer.get('mac_headers_crc24_passed', 0)}/{hdr_layer.get('mac_headers_candidates', 0)} 通过"
        ),
        protocol_data={
            "receiver_counts": counts,
            "frame_ids": [f.get("frame_id") for f in frames],
            "mac_summary": {
                k: mac_sum.get(k)
                for k in ("ldpc_layer", "mac_header_layer", "mac_record_layer", "cross_frame_rlc_candidates")
            },
        },
    )
    doc["lineage"] = lineage
    atomic_write_json(out_dir / "summary.json", doc)
    return 0


def _stage_receive(manifest: Dict[str, Any], out_dir: Path) -> int:
    if manifest.get("parent_run_dir") and manifest.get("scope"):
        return _stage_receive_incremental(manifest, out_dir)
    run_id = manifest["run_id"]
    capture = manifest["capture"]
    options = manifest.get("options") or {}
    rec_dir = out_dir / "receiver"
    rec_dir.mkdir(parents=True, exist_ok=True)
    input_level = capture.get("input_level", "raw_iq")

    if input_level == "observed_frequency_grid":
        cmd = [
            sys.executable, "-B", "-m", "receiver_v1.archive",
            "--input", str(capture["path"]),
            "--out", str(rec_dir),
        ]
        if options.get("limit"):
            cmd += ["--limit", str(int(options["limit"]))]
        if options.get("workers"):
            cmd += ["--workers", str(int(options["workers"]))]
        append_event(out_dir, "receive", "启动 Starlink 频域归档接收器 (receiver_v1.archive)")
        proc = subprocess.run(cmd, cwd=str(PLATFORM_ROOT), env=_sub_env())
        if proc.returncode != 0:
            return proc.returncode
        result = read_json_optional(rec_dir / "result.json", {})
        counts = result.get("counts") or {}
        from receiver_v1.mac_layer import process_receiver_dir
        mac_sum = process_receiver_dir(rec_dir) if (rec_dir / "result.json").is_file() else {}
        hdr_layer = mac_sum.get("mac_header_layer") or {}
        rec_layer = mac_sum.get("mac_record_layer") or {}
        append_event(
            out_dir,
            "mac",
            f"L4->L5 解扰与 MAC 校验完成：MAC 头 CRC-24 {hdr_layer.get('mac_headers_crc24_passed', 0)}/{hdr_layer.get('mac_headers_candidates', 0)} 通过",
        )
        write_artifacts(out_dir, _collect_artifacts(out_dir))
        write_summary(
            out_dir,
            run_id=run_id,
            protocol="starlink_ku",
            status="completed",
            input_sha256=capture["sha256"],
            metrics={
                "input_level": input_level,
                "frames": counts.get("frames"),
                "declared_words": counts.get("declared"),
                "decoded_words": counts.get("decoded"),
                "unresolved_words": counts.get("unresolved"),
                "mac_headers_crc24_passed": hdr_layer.get("mac_headers_crc24_passed"),
                "mac_headers_candidates": hdr_layer.get("mac_headers_candidates"),
                "records_complete": rec_layer.get("records_complete"),
                "records_with_codeword_gaps": rec_layer.get("records_with_codeword_gaps"),
                "records_declared": rec_layer.get("records_declared"),
            },
            message=(
                f"频域归档接收完成：{counts.get('decoded', 0)}/{counts.get('declared', 0)} 字译码通过，"
                f"MAC 头 CRC-24 {hdr_layer.get('mac_headers_crc24_passed', 0)}/{hdr_layer.get('mac_headers_candidates', 0)} 通过"
            ),
            protocol_data={
                "receiver_counts": counts,
                "mac_summary": {
                    k: mac_sum.get(k)
                    for k in ("ldpc_layer", "mac_header_layer", "mac_record_layer", "cross_frame_rlc_candidates")
                },
            },
        )
        return 0

    # Time-domain raw IQ path
    fs = options.get("sample_rate_hz") or capture.get("sample_rate_hz")
    fmt = options.get("format") or capture.get("format")
    if not fs or float(fs) <= 0:
        write_summary(
            out_dir,
            run_id=run_id,
            protocol="starlink_ku",
            status="needs_input",
            input_sha256=capture["sha256"],
            metrics={},
            message="Starlink 时域接收缺少可靠复数采样率 sample_rate_hz，请补充后恢复。",
        )
        return 2

    if not fmt:
        write_summary(
            out_dir,
            run_id=run_id,
            protocol="starlink_ku",
            status="needs_input",
            input_sha256=capture["sha256"],
            metrics={"sample_rate_hz": float(fs)},
            message="裸 IQ 文件格式未指定，请补充 format（如 ci16le / cf32le / csv-iq）后恢复。",
        )
        return 2

    cmd = [
        sys.executable, "-B", "-m", "receiver_v1.run",
        "--input", str(capture["path"]),
        "--sample-rate", str(float(fs)),
        "--format", str(fmt),
        "--out", str(rec_dir),
    ]
    hide_mcs = options.get("hide_mcs") or []
    if hide_mcs:
        cmd += ["--hide-mcs", ",".join(str(int(m)) for m in hide_mcs)]

    append_event(out_dir, "receive", f"启动 Starlink 时域接收机 ({fmt}, {float(fs)/1e6:.2f} MS/s)")
    proc = subprocess.run(cmd, cwd=str(PLATFORM_ROOT), env=_sub_env())
    if proc.returncode != 0:
        return proc.returncode

    result = read_json_optional(rec_dir / "result.json", {})
    counts = result.get("counts") or {}
    frames = result.get("frames") or []
    from receiver_v1.mac_layer import process_receiver_dir
    mac_sum = process_receiver_dir(rec_dir) if (rec_dir / "result.json").is_file() else {}
    hdr_layer = mac_sum.get("mac_header_layer") or {}
    rec_layer = mac_sum.get("mac_record_layer") or {}
    append_event(
        out_dir,
        "mac",
        f"L4->L5 解扰与 MAC 校验完成：MAC 头 CRC-24 {hdr_layer.get('mac_headers_crc24_passed', 0)}/{hdr_layer.get('mac_headers_candidates', 0)} 通过",
    )
    write_artifacts(out_dir, _collect_artifacts(out_dir))
    write_summary(
        out_dir,
        run_id=run_id,
        protocol="starlink_ku",
        status="completed",
        input_sha256=capture["sha256"],
        metrics={
            "input_level": input_level,
            "sample_rate_hz": float(fs),
            "accepted_frames": len(frames),
            "declared_words": counts.get("declared"),
            "attempted_words": counts.get("attempted"),
            "decoded_words": counts.get("decoded"),
            "unresolved_words": counts.get("unresolved"),
            "mac_headers_crc24_passed": hdr_layer.get("mac_headers_crc24_passed"),
            "mac_headers_candidates": hdr_layer.get("mac_headers_candidates"),
            "records_complete": rec_layer.get("records_complete"),
            "records_with_codeword_gaps": rec_layer.get("records_with_codeword_gaps"),
            "records_declared": rec_layer.get("records_declared"),
        },
        message=(
            f"Starlink 时域接收完成：{len(frames)} 帧，{counts.get('decoded', 0)}/{counts.get('declared', 0)} 字译码通过，"
            f"MAC 头 CRC-24 {hdr_layer.get('mac_headers_crc24_passed', 0)}/{hdr_layer.get('mac_headers_candidates', 0)} 通过"
        ),
        protocol_data={
            "receiver_counts": counts,
            "coverage": result.get("coverage") or {},
            "frame_ids": [f.get("frame_id") for f in frames],
            "mac_summary": {
                k: mac_sum.get(k)
                for k in ("ldpc_layer", "mac_header_layer", "mac_record_layer", "cross_frame_rlc_candidates")
            },
        },
    )
    return 0


def _stage_research(manifest: Dict[str, Any], out_dir: Path) -> int:
    rec_dir = out_dir / "receiver"
    if not (rec_dir / "result.json").is_file() and not (rec_dir / "research-index.json").is_file():
        return 0
    options = manifest.get("options") or {}
    if not options.get("enable_research", False) and not options.get("hide_mcs"):
        # Skip expensive blind LLM research unless explicitly requested or unknown MCS policy is active
        return 0

    res_dir = out_dir / "research"
    cmd = [
        sys.executable, "-B", "-m", "research_v1.followup",
        "--receiver-dir", str(rec_dir),
        "--out", str(res_dir),
    ]
    append_event(out_dir, "research", "触发未知 MCS 内层隔离研究 (research_v1.followup)")
    proc = subprocess.run(cmd, cwd=str(PLATFORM_ROOT), env=_sub_env())
    if proc.returncode != 0:
        return proc.returncode

    report = read_json_optional(res_dir / "report.json", {})
    prev = read_json_optional(out_dir / "summary.json", {})
    pdata = dict(prev.get("protocol_data") or {})
    pdata["research_groups"] = report.get("groups") or []
    write_artifacts(out_dir, _collect_artifacts(out_dir))
    write_summary(
        out_dir,
        run_id=manifest["run_id"],
        protocol="starlink_ku",
        status=prev.get("status") or "completed",
        input_sha256=manifest["capture"]["sha256"],
        metrics=prev.get("metrics") or {},
        message=(prev.get("message") or "") + f"；研究组数 {len(pdata['research_groups'])}",
        protocol_data=pdata,
    )
    return 0


def _stage_judge(manifest: Dict[str, Any], out_dir: Path) -> int:
    ref_file = PLATFORM_ROOT / "runtime" / "judge_v1" / "word-reference.json"
    rec_dir = out_dir / "receiver"
    if not ref_file.is_file() or not (rec_dir / "result.json").is_file():
        return 0
    # Only score captures that match the golden reference capture SHA-256
    ref_doc = read_json_optional(ref_file, {})
    if ref_doc.get("capture_sha256") != manifest["capture"].get("sha256"):
        return 0

    assess_path = out_dir / "assessment.json"
    cmd = [
        sys.executable, "-B", "-m", "receiver_v1.judge", "score",
        "--work", str(rec_dir),
        "--out", str(assess_path),
    ]
    append_event(out_dir, "judge", "匹配西电独立参照基线，执行逐字独立裁判")
    proc = subprocess.run(cmd, cwd=str(PLATFORM_ROOT), env=_sub_env())
    if proc.returncode != 0:
        return proc.returncode

    assess = read_json_optional(assess_path, {})
    prev = read_json_optional(out_dir / "summary.json", {})
    metrics = dict(prev.get("metrics") or {})
    for k in ("bit_exact", "reference_count", "differing_bits", "new_candidates"):
        if k in assess:
            metrics[k] = assess[k]
    pdata = dict(prev.get("protocol_data") or {})
    pdata["assessment"] = assess
    write_artifacts(out_dir, _collect_artifacts(out_dir))
    write_summary(
        out_dir,
        run_id=manifest["run_id"],
        protocol="starlink_ku",
        status="completed",
        input_sha256=manifest["capture"]["sha256"],
        metrics=metrics,
        message=(prev.get("message") or "") + f"；独立裁判 {assess.get('bit_exact')}/{assess.get('reference_count')} 逐比特一致",
        protocol_data=pdata,
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Starlink Ku Protocol Pack Adapter")
    parser.add_argument("--stage", required=True, choices=("receive", "research", "judge"))
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    out_dir = Path(args.out)

    if args.stage == "receive":
        rc = _stage_receive(manifest, out_dir)
    elif args.stage == "research":
        rc = _stage_research(manifest, out_dir)
    else:
        rc = _stage_judge(manifest, out_dir)
    sys.exit(rc)


if __name__ == "__main__":
    main()
