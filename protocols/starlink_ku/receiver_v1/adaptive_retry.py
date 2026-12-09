"""WP2.3: Adaptive 3-tier hard-codeword retry (`adaptive_word_retry`) and independent verification gates (G10).

Strategies:
  - S1 (`S1_neighbor_channel`): Neighbor-assisted local channel & constellation center recalibration
  - S2 (`S2_extended_sparse_punctured`): Un-eliminated parent sparse parity-check graph preserving unsent
    punctured parity variables (0 LLR) for heavily punctured high-rate MCS (e.g., D >= 512: MCS 88/92/93)
  - S3 (`S3_scale_or_microshift`): LLR temperature scale sweep {0.02, 0.04, 0.08} & bounded +/-1..2 micro-shift

Hard acceptance gates (ALL 4 required; anti-false-convergence):
  1. Effective transmitted-domain syndrome weight Hc == 0
  2. Systematic bits re-encoded via H_p^{-1} H_u u match 100% of N transmitted bits
  3. Transmitted parity hard-decision agreement on raw received soft symbols >= 0.88 AND mean signed LLR > 0
  4. Auxiliary MAC header CRC-24 cross-check on allocation word 0 (no known header format violation)

Strictly forbidden from reading any ground truth, author hard decisions, or `runtime/judge_v1/`.
"""

from collections import defaultdict
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

PACK_DIR = Path(__file__).resolve().parents[1]
PLATFORM_ROOT = PACK_DIR.parents[1]
for _p in (str(PLATFORM_ROOT), str(PACK_DIR), str(PLATFORM_ROOT / "upstream" / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from core.contracts import atomic_write_json
from core.paths import RUNS_DIR
from core.signal_kit.gf2_utils import syndrome_weight
from receiver_v1 import mac_layer


VERIFICATION_TIERS = (
    "tier_1_intra_frame_holdout",
    "tier_2_multi_frame_same_capture",
    "tier_3_cross_capture_verified",
)

PARITY_AGREEMENT_MIN = 0.88
LLR_TEMP_SCALES = (0.02, 0.04, 0.08)


def classify_verification_tier(distinct_captures: int, distinct_frames: int) -> str:
    """Classify code profile evidence strength into SPEC 3.3.3 verification_tier enum."""
    if distinct_captures >= 2:
        return "tier_3_cross_capture_verified"
    if distinct_frames >= 2:
        return "tier_2_multi_frame_same_capture"
    return "tier_1_intra_frame_holdout"


def _raw_soft_llr(profile: Any, raw_soft: np.ndarray, scale: float = 0.04) -> np.ndarray:
    """Compute raw soft-symbol LLRs directly on uncalibrated received complex symbols."""
    z = np.asarray(raw_soft, dtype=np.complex128).ravel()
    z = z / np.sqrt(max(float(np.mean(np.abs(z) ** 2)), 1e-12))
    points = profile.points  # shape (2^width,) ordered by LSB-first label integer
    width = profile.width
    m = len(points)
    labels = ((np.arange(m)[:, None] >> np.arange(width)[None, :]) & 1).astype(bool)
    dist = (np.abs(z[:, None] - points[None, :]) ** 2) / float(scale)
    llrs = np.column_stack([
        dist[:, labels[:, b]].min(axis=1) - dist[:, ~labels[:, b]].min(axis=1)
        for b in range(width)
    ]).ravel()[: profile.n]
    return llrs


def encode_systematic_bits(profile: Any, info_bits: Sequence[int]) -> np.ndarray:
    """Re-encode pre-descramble transmitted systematic bits `u[0..K-1]` via `H_p^{-1} H_u u`."""
    info = (np.asarray(info_bits, dtype=np.uint8).ravel() & np.uint8(1))
    rhs = np.bitwise_xor.reduce(np.r_[info.astype(bool), False][profile.columns], axis=1)
    target = int.from_bytes(np.packbits(rhs, bitorder="little").tobytes(), "little")
    parity = np.fromiter(
        ((target & row).bit_count() & 1 for row in profile.inverse),
        dtype=np.uint8,
        count=profile.n - profile.k,
    )
    return np.concatenate((info, parity))


def verify_rescued_codeword(
    profile: Any,
    codeword_bits: Sequence[int],
    raw_soft_symbols: np.ndarray,
    *,
    effective_h_rows: Sequence[Sequence[int]],
    is_alloc_first_word: bool = False,
    header_group: Optional[str] = None,
) -> Dict[str, Any]:
    """Independent 4-gate verifier for any rescued codeword.

    Flipping even a single parity bit causes Gate 1 (`syndrome_weight > 0`) and Gate 2 (`reencode_exact=False`)
    to immediately reject the codeword.
    """
    cw = (np.asarray(codeword_bits, dtype=np.uint8).ravel() & np.uint8(1))
    if cw.size != profile.n:
        return {"accepted": False, "reason": f"length_mismatch:{cw.size}!={profile.n}", "syndrome_weight": -1}

    # Gate 1: Effective transmitted-domain parity-check matrix Hc == 0
    syn = syndrome_weight(effective_h_rows, cw)
    gate1_hc_zero = syn == 0

    # Gate 2: Re-encode systematic bits via H_p^{-1} H_u u and verify 100% bit-exact match
    reencoded_cw = encode_systematic_bits(profile, cw[: profile.k])
    reencode_diff = int(np.sum(reencoded_cw != cw))
    gate2_reencode = reencode_diff == 0

    # Gate 3: Raw received soft-symbol parity hard-decision agreement >= 0.88 & mean signed LLR > 0
    raw_llr = _raw_soft_llr(profile, raw_soft_symbols, scale=0.04)
    hard_raw = (raw_llr < 0).astype(np.uint8)
    parity_agree = float(np.mean(hard_raw[profile.k :] == cw[profile.k :]))
    mean_signed_llr = float(np.mean(np.where(cw.astype(bool), -raw_llr, raw_llr)))
    gate3_soft = (parity_agree >= PARITY_AGREEMENT_MIN) and (mean_signed_llr > 0.0)

    # Gate 4: Auxiliary MAC CRC-24 cross-check if allocation word 0 has a recognized MAC prefix
    mac_check: Dict[str, Any] = {"checked": False, "violation": False}
    if is_alloc_first_word and (profile.k % 8 == 0):
        _, proto_bytes = mac_layer.descramble_codeword(cw[: profile.k])
        hdr = mac_layer.check_mac_header(proto_bytes, block_group=header_group)
        mac_check = {
            "checked": True,
            "is_candidate": hdr.get("is_candidate", False),
            "header_type": hdr.get("header_type"),
            "crc_pass": hdr.get("crc_pass", False),
            "violation": bool(hdr.get("is_candidate") and not hdr.get("crc_pass")),
        }
    gate4_mac = not mac_check["violation"]

    accepted = bool(gate1_hc_zero and gate2_reencode and gate3_soft and gate4_mac)
    reasons = []
    if not gate1_hc_zero:
        reasons.append(f"nonzero_syndrome:{syn}")
    if not gate2_reencode:
        reasons.append(f"reencode_mismatch:{reencode_diff}")
    if not gate3_soft:
        reasons.append(f"soft_gate_failed:parity_agree={parity_agree:.4f},mean_llr={mean_signed_llr:.4f}")
    if not gate4_mac:
        reasons.append("mac_header_crc24_violation")

    return {
        "accepted": accepted,
        "syndrome_weight": int(syn),
        "reencode_exact": gate2_reencode,
        "reencode_diff_bits": reencode_diff,
        "raw_parity_hard_agreement": round(parity_agree, 6),
        "raw_mean_signed_llr": round(mean_signed_llr, 6),
        "mac_crosscheck": mac_check,
        "reason": "all_4_gates_passed" if accepted else ";".join(reasons),
    }


def _collect_training_neighbors(base_dir: Path, words: List[Dict[str, Any]], bank: Any, alphabets: Dict[str, Any]):
    """Collect verified sibling words from the SAME frame for S1 local channel recalibration."""
    grouped = defaultdict(list)
    for w in words:
        if w.get("decode_status") == "decoded" and w.get("final_syndrome") == 0 and w.get("codeword_ref"):
            grouped[(w.get("header_group"), w.get("allocation_id"), w.get("mcs"))].append(w)

    train = defaultdict(list)
    for (_, _, mcs), items in grouped.items():
        if mcs not in bank.formats:
            continue
        conf = bank.formats[mcs]
        alphabet = alphabets[conf["modulation"]]
        width = len(alphabet).bit_length() - 1
        step = max(1, (len(items) + 7) // 8)
        for w in items[::step]:
            cpath = (base_dir / str(w["codeword_ref"])).resolve()
            if not cpath.is_file():
                continue
            code = np.unpackbits(np.fromfile(cpath, dtype=np.uint8), bitorder="big")[: conf["N"]]
            complete = conf["N"] // width
            ideals = alphabet[code[: complete * width].reshape(complete, width) @ (1 << np.arange(width))]
            start = int(w["resource_start"])
            train[width].append((start + np.arange(0, complete, 3), ideals[::3]))
    return train


def retry_failed_words(
    rec_dir: Path,
    *,
    frame_ids: Optional[Sequence[str]] = None,
    max_words: int = 64,
    allow_micro_shift: bool = False,
    write_outputs: bool = True,
) -> Dict[str, Any]:
    """Run 3-tier adaptive rescue on failed known-MCS words in a receiver_v1 directory."""
    import recover_ut_ldpc_archive as operators

    rec_dir = Path(rec_dir)
    top_path = rec_dir / "result.json"
    if not top_path.is_file():
        raise FileNotFoundError(f"Receiver result.json not found in {rec_dir}")
    top_doc = json.loads(top_path.read_text(encoding="utf-8"))

    # Locate frame shards
    shards: List[Tuple[Path, Path, Dict[str, Any]]] = []
    if "words" in top_doc:
        shards.append((rec_dir, top_path, top_doc))
    else:
        for fr in top_doc.get("frames") or []:
            lref = fr.get("ledger_ref")
            if not lref:
                continue
            lpath = rec_dir / lref
            if lpath.is_file():
                shards.append((lpath.parent, lpath, json.loads(lpath.read_text(encoding="utf-8"))))

    filter_fids = set(str(x) for x in frame_ids) if frame_ids else None
    bank = operators.Codes()
    alphabets = operators.alphabets()
    worker_bin = Path(__file__).resolve().parent / "ldpc_worker"
    worker = operators.Worker(worker_bin)
    profiles: Dict[int, Any] = {}

    def get_profile(m: int):
        if m not in profiles:
            conf = bank.formats[m]
            profiles[m] = operators.Profile(m, bank, alphabets[conf["modulation"]])
        return profiles[m]

    attempted = 0
    recovered = 0
    rejected_by_gate = 0
    strategy_counts: Dict[str, int] = {}
    rescued_items: List[Dict[str, Any]] = []

    try:
        for base_dir, shard_path, sdoc in shards:
            if attempted >= max_words:
                break
            words = sdoc.get("words") or []
            todo = [
                w for w in words
                if w.get("profile_status") == "known"
                and w.get("decode_status") != "decoded"
                and (filter_fids is None or str(w.get("frame_id")) in filter_fids)
            ]
            if not todo:
                continue

            # Group by soft_ref so we load each frame grid once
            by_soft: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for w in todo:
                if w.get("soft_ref") and w.get("resource_start") is not None and w.get("resource_end") is not None:
                    by_soft[str(w["soft_ref"])].append(w)

            for soft_ref, grp_words in by_soft.items():
                if attempted >= max_words:
                    break
                soft_path = (base_dir / soft_ref).resolve()
                if not soft_path.is_file():
                    continue
                grid = np.memmap(soft_path, dtype="<c8", mode="r")
                fid_words = [w for w in words if w.get("soft_ref") == soft_ref]
                train = _collect_training_neighbors(base_dir, fid_words, bank, alphabets)
                frame_gain, _ = operators.frame_channel(grid, train)

                shard_modified = False
                for w in grp_words:
                    if attempted >= max_words:
                        break
                    mcs = int(w["mcs"])
                    if mcs not in bank.formats:
                        continue
                    attempted += 1
                    spec = get_profile(mcs)
                    h_rows = spec.rows
                    start = int(w["resource_start"])
                    end = int(w["resource_end"])
                    if end - start != spec.q or not (0 <= start < end <= len(grid)):
                        continue

                    pos = np.arange(start, end)
                    nearby = train.get(spec.width, ())
                    nearby = sorted(nearby, key=lambda item: abs(float(item[0].mean()) - start))[:8]
                    local_train = {spec.width: nearby} if nearby else {}
                    metric_local, _ = operators.metric(spec, pos, grid, frame_gain, local_train, slope=True, frequency_noise=True)
                    seed = int(start + int(w.get("word_ordinal", 0)))
                    raw_slice = np.asarray(grid[start:end], dtype=np.complex128)

                    # Build ordered strategy trial plan
                    is_heavily_punctured = (spec.sparse is not None) and (spec.extra >= 512)
                    trials: List[Tuple[str, Any, Tuple[Any, ...], int]] = []
                    if is_heavily_punctured:
                        # Prioritize S2 extended sparse punctured graph for heavily punctured high-rate codes (e.g. MCS 88/92/93)
                        trials.append(("S2_extended_sparse_punctured", metric_local, ("s2_sparse_ms", True, 60, 0, True, 0, 1.0, 0.84), 0))
                        trials.append(("S2_extended_sparse_punctured", metric_local, ("s2_sparse_joint", True, 45, 5, True, 0, 1.12, 0.88), 0))
                        trials.append(("S1_neighbor_channel", metric_local, ("s1_eff_ms", False, 60, 0, True, 0, 1.0, 0.84), 0))
                    else:
                        # S1: Neighbor-assisted local channel recalibration
                        trials.append(("S1_neighbor_channel", metric_local, ("s1_eff_ms", False, 50, 0, True, 0, 1.0, 0.84), 0))
                        trials.append(("S1_neighbor_channel", metric_local, ("s1_eff_joint", False, 36, 5, True, 0, 1.12, 0.88), 0))
                        # S2: Extended sparse punctured graph (if available for this MCS)
                        if spec.sparse is not None:
                            trials.append(("S2_extended_sparse_punctured", metric_local, ("s2_sparse_ms", True, 50, 0, True, 0, 1.0, 0.84), 0))
                            trials.append(("S2_extended_sparse_punctured", metric_local, ("s2_sparse_joint", True, 36, 5, True, 0, 1.12, 0.88), 0))

                    # S3: LLR temperature scale sweep {0.02, 0.04, 0.08} & optional +/-1..2 micro-shift
                    shift_list = (-2, -1, 1, 2) if (allow_micro_shift or w.get("boundary_uncertain")) else ()
                    for temp_scale in LLR_TEMP_SCALES:
                        mult = 0.04 / temp_scale
                        trials.append(("S3_scale_or_microshift", metric_local, (f"s3_scale_{temp_scale}", bool(spec.sparse is not None), 50, 0, False, 0, mult, 0.85), 0))
                    for sh in shift_list:
                        s_sh = start + sh
                        e_sh = end + sh
                        if 0 <= s_sh < e_sh <= len(grid):
                            pos_sh = np.arange(s_sh, e_sh)
                            m_sh, _ = operators.metric(spec, pos_sh, grid, frame_gain, local_train, slope=True, frequency_noise=True)
                            trials.append(("S3_scale_or_microshift", m_sh, (f"s3_shift_{sh}", bool(spec.sparse is not None), 45, 0, True, 0, 1.0, 0.84), sh))

                    win_cw = None
                    win_strategy = None
                    win_verify = None
                    win_shift = 0
                    for strat_name, met, opt_tuple, sh in trials:
                        ans, _ = worker.decode(spec, met, None, opt_tuple, seed)
                        if not ans:
                            continue
                        raw_sys, _ = ans
                        cand_cw = spec.encode(raw_sys)
                        eval_raw = np.asarray(grid[start + sh : end + sh], dtype=np.complex128)
                        ver = verify_rescued_codeword(
                            spec,
                            cand_cw,
                            eval_raw,
                            effective_h_rows=h_rows,
                            is_alloc_first_word=(int(w.get("word_ordinal", -1)) == 0),
                            header_group=str(w.get("header_group") or ""),
                        )
                        if ver["accepted"]:
                            win_cw = cand_cw
                            win_strategy = strat_name
                            win_verify = ver
                            win_shift = sh
                            break
                        else:
                            rejected_by_gate += 1

                    if win_cw is None or win_verify is None:
                        continue

                    recovered += 1
                    strategy_counts[win_strategy] = strategy_counts.get(win_strategy, 0) + 1
                    fid = str(w.get("frame_id"))
                    grp = str(w.get("header_group"))
                    aidx = int(w.get("allocation_id", 0))
                    word_ord = int(w.get("word_ordinal", 0))

                    info_bits = win_cw[: spec.k]
                    entry_summary = {
                        "frame_id": fid,
                        "header_group": grp,
                        "allocation_id": aidx,
                        "word_ordinal": word_ord,
                        "mcs": mcs,
                        "strategy": win_strategy,
                        "resource_shift": win_shift,
                        "evidence_role": "adaptive_rescue",
                        "verification": win_verify,
                    }

                    if write_outputs:
                        bits_dir = base_dir / "bits"
                        bits_dir.mkdir(parents=True, exist_ok=True)
                        stem = f"bits/{fid}-{grp}-{aidx}-{word_ord}"
                        info_rel = stem + "-info.bin"
                        cw_rel = stem + "-codeword.bin"
                        np.packbits(info_bits, bitorder="big").tofile(base_dir / info_rel)
                        np.packbits(win_cw, bitorder="big").tofile(base_dir / cw_rel)
                        _, proto_b = mac_layer.descramble_codeword(info_bits)
                        desc_rel = stem + "-descrambled.bin"
                        (base_dir / desc_rel).write_bytes(proto_b)

                        w["decode_status"] = "decoded"
                        w["evidence_role"] = "adaptive_rescue"
                        w["rescue_strategy"] = win_strategy
                        w["final_syndrome"] = 0
                        w["reencoded"] = True
                        w["raw_parity_hard_agreement"] = win_verify["raw_parity_hard_agreement"]
                        w["raw_mean_signed_llr"] = win_verify["raw_mean_signed_llr"]
                        w["info_ref"] = info_rel
                        w["codeword_ref"] = cw_rel
                        w["descrambled_ref"] = desc_rel
                        shard_modified = True
                        entry_summary["codeword_ref"] = cw_rel
                        entry_summary["info_ref"] = info_rel

                    rescued_items.append(entry_summary)

                if shard_modified and write_outputs:
                    sdoc["counts"] = dict(
                        frames=len(sdoc.get("frames") or []),
                        allocations=len(sdoc.get("allocations") or []),
                        declared=len(words),
                        decoded=sum(1 for x in words if x.get("decode_status") == "decoded"),
                        attempted=sum(1 for x in words if x.get("decode_status") in ("decoded", "failed")),
                    )
                    atomic_write_json(shard_path, sdoc)
    finally:
        worker.close()

    report = {
        "ok": True,
        "receiver_dir": str(rec_dir),
        "attempted_failed_words": attempted,
        "recovered_words": recovered,
        "rejected_by_hard_gates": rejected_by_gate,
        "strategy_breakdown": strategy_counts,
        "hard_gates": {
            "hc_zero_required": True,
            "reencode_exact_required": True,
            "parity_hard_agreement_min": PARITY_AGREEMENT_MIN,
            "mean_signed_llr_gt": 0.0,
            "mac_crosscheck_enabled": True,
        },
        "rescued": rescued_items,
    }
    if write_outputs:
        atomic_write_json(rec_dir / "adaptive_retry_summary.json", report)
    return report


def run_adaptive_word_retry_tool(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    run_id = args.get("run_id")
    rec_dir_arg = args.get("receiver_dir")
    if rec_dir_arg:
        rec_dir = Path(str(rec_dir_arg))
    elif run_id:
        rec_dir = RUNS_DIR / str(run_id) / "receiver"
    else:
        raise ValueError("Either run_id or receiver_dir is required")
    return retry_failed_words(
        rec_dir,
        frame_ids=args.get("frame_ids"),
        max_words=int(args.get("max_words") or 64),
        allow_micro_shift=bool(args.get("allow_micro_shift", False)),
        write_outputs=bool(args.get("write_outputs", True)),
    )


def register_tools(registry: Dict[str, Dict[str, Any]]) -> None:
    registry["adaptive_word_retry"] = {
        "description": "对首遍未通过的已知 MCS 困难码字执行三级自适应重译（S1 邻字信道重校准 / S2 保留删余未知变量的扩展稀疏译码图 / S3 尺度与微移），严格执行 Hc==0、重编码100%一致、奇偶硬判符合率>=0.88 与平均带符号LLR>0 硬门槛。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "maxLength": 128},
                "receiver_dir": {"type": "string", "maxLength": 400},
                "frame_ids": {"type": "array", "items": {"type": "string", "maxLength": 64}},
                "max_words": {"type": "integer", "minimum": 1, "maximum": 256},
                "allow_micro_shift": {"type": "boolean"},
                "write_outputs": {"type": "boolean"},
            },
            "required": [],
            "additionalProperties": False,
        },
        "blind_safe": False,
        "handler": run_adaptive_word_retry_tool,
    }
