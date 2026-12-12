"""Materialize the post-research Starlink ledger without rewriting receiver evidence."""
import json
from zipfile import ZipFile, ZIP_DEFLATED
from pathlib import Path

from core.contracts import atomic_write_json

IDENTITY = ("frame_id", "header_group", "allocation_id", "word_ordinal", "mcs")


def _index(words):
    result = {}
    for row in words:
        key = tuple(row[k] for k in IDENTITY)
        if key in result:
            raise ValueError(f"duplicate codeword identity: {key}")
        result[key] = row
    return result


def _export_bits(source: Path, dest: Path, word: dict, index: int) -> None:
    for field in ("info", "codeword"):
        rel = word[field + "_ref"]
        path = (source / rel).resolve(strict=True)
        if not path.is_relative_to(source.resolve()):
            raise ValueError("exported bits fall outside their evidence directory")
        valid = word[field + "_bit_length"]
        if type(valid) is not int or valid <= 0 or path.stat().st_size != (valid + 7) // 8:
            raise ValueError(f"invalid {field} length for codeword {index}")
        new_ref = f"bits/{index:06d}-{field}.bin"
        dest_path = dest / new_ref
        tmp = dest_path.with_suffix(".tmp")
        tmp.write_bytes(path.read_bytes())
        tmp.replace(dest_path)
        word[field + "_ref"] = new_ref
    word["bit_order"] = "msb0"


def materialize(out_dir: Path, report=None):
    """Preserve receiver ordering. Only a verified update may fill an undecoded slot."""
    receiver = out_dir / "receiver"
    ledger = json.loads((receiver / "result.json").read_text(encoding="utf-8"))
    rows = _index(ledger["words"])
    if len(rows) != ledger["counts"]["declared"]:
        raise ValueError("declared codeword count differs from the receiver ledger")
    updates = _index((report or {}).get("words", []))
    if updates.keys() - rows.keys():
        raise ValueError("research results reference undeclared codewords")
    dest = out_dir / "final"
    (dest / "bits").mkdir(parents=True, exist_ok=True)
    patched = 0
    for i, (key, word) in enumerate(rows.items()):
        update = updates.get(key)
        word["origin_stage"] = "receiver"
        word.pop("descrambled_ref", None)
        if update and word.get("decode_status") != "decoded":
            if update["decode_status"] == "decoded":
                word["receiver_status"] = word["decode_status"]
                word.pop("reason", None)
                word.update(update)
                word["origin_stage"] = "research"
                patched += 1
            else:
                word["research_status"] = update["decode_status"]
                word["research_reason"] = update.get("reason")
        if word["decode_status"] == "decoded":
            _export_bits(out_dir / word["origin_stage"], dest, word, i)

    # Raw observations live in the receiver checkpoint; final bit files are self-contained.
    for record in [*ledger["frames"], *ledger["allocations"], *ledger["words"]]:
        if record.get("soft_ref"):
            record["soft_ref"] = "../receiver/" + record["soft_ref"]
    ledger["artifacts"] = {name: "../receiver/" + ref for name, ref in ledger.get("artifacts", {}).items()}
    decoded = sum(row["decode_status"] == "decoded" for row in rows.values())
    ledger["counts"].update(
        decoded=decoded,
        attempted=sum(row["decode_status"] in ("decoded", "failed") for row in rows.values()),
        unresolved=len(rows) - decoded,
        research_restored=patched,
    )
    atomic_write_json(dest / "result.json", ledger)
    return ledger

def export_bundle(dest: Path):
    """Publish a self-contained bit export without soft samples or private research state."""
    ledger = json.loads((dest / "result.json").read_text(encoding="utf-8"))
    ledger["input"] = {k: ledger["input"][k] for k in ("sha256", "format", "sample_rate_hz", "input_layer")
                       if k in ledger["input"]}
    ledger.pop("artifacts", None)
    for collection in ("frames", "allocations", "words"):
        for row in ledger[collection]:
            row.pop("soft_ref", None)
    tmp = dest / "exports.zip.tmp"
    with ZipFile(tmp, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr("result.json", json.dumps(ledger, ensure_ascii=False, allow_nan=False).encode())
        archive.write(dest / "mac_summary.json", "mac_summary.json")
        for row in ledger["words"]:
            if row["decode_status"] != "decoded":
                continue
            for key in ("info_ref", "codeword_ref", "descrambled_ref"):
                if row.get(key):
                    rel = Path(row[key])
                    if rel.parent != Path("bits") or rel.suffix != ".bin":
                        raise ValueError("unexpected final codeword export path")
                    archive.write(dest / rel, rel.as_posix())
    tmp.replace(dest / "exports.zip")
