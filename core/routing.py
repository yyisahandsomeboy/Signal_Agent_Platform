"""Select a compatible pack before dispatch. Nothing here infers a radio protocol."""
from sources.offline_file import normalize_format, positive_rate


def choose_pack(registry, capture, requested=None):
    level = capture["input_level"]
    if requested:
        return registry.get(requested), "explicit"
    if capture.get("protocol_hint"):
        return registry.get(capture["protocol_hint"]), "capture_hint"

    candidates = []
    for item in registry.list_protocols():
        defaults = item["metadata"].get("default_for_input_levels", [])
        if level in defaults or (item["metadata"].get("is_default") and level == "raw_iq"):
            candidates.append(item["id"])
    if len(candidates) != 1:
        raise ValueError(f"Expected one default for {level}, found {candidates}. Specify a protocol explicitly.")
    return registry.get(candidates[0]), "input_default"


def validate_input(spec, capture, options):
    level = capture["input_level"]
    if level not in spec.supported_input_levels:
        raise ValueError(f"{spec.id} cannot read input_level={level}")
    fmt = normalize_format(options.get("format")) or normalize_format(capture["format"])
    fs = positive_rate(options.get("sample_rate_hz")) or positive_rate(capture.get("sample_rate_hz"))
    if spec.supported_formats and fmt and fmt not in spec.supported_formats:
        raise ValueError(f"{spec.id} does not support format={fmt}")
    if fmt and capture.get("format") and fmt != normalize_format(capture["format"]):
        raise ValueError("Format conflicts with this capture. Register a separate interpretation.")
    if fs and capture.get("sample_rate_hz") and fs != capture["sample_rate_hz"]:
        raise ValueError("Sample rate conflicts with this capture. Register a separate interpretation.")
    if level != "raw_iq" and not fmt:
        raise ValueError("Specify the input container layout before dispatch")
    if "format" in options:
        options["format"] = fmt
    if "sample_rate_hz" in options:
        options["sample_rate_hz"] = fs
    budget = options.get("budget_seconds", 3600)
    if type(budget) is not int or budget <= 0:
        raise ValueError("budget_seconds must be a positive integer")


def effective_input(detail):
    """Read actual interpretation, including the options used by legacy workers."""
    run = detail["run"]
    options = run.get("options") or {}
    capture = detail["capture"]
    return {
        field: options.get(field) or capture.get(field)
        for field in ("input_level", "format", "sample_rate_hz")
    }


def comparison_issues(a, b):
    issues = []
    if effective_input(a) != effective_input(b):
        issues.append("sample_interpretation")
    for key in ("protocol_version", "mode"):
        if a["run"].get(key) != b["run"].get(key):
            issues.append(key)
    sa, sb = a["summary"], b["summary"]
    ma, mb = sa.get("metrics", {}), sb.get("metrics", {})
    support_a = sa.get("comparison_support")
    support_b = sb.get("comparison_support")
    if support_a or support_b:
        if not support_a or support_a != support_b:
            issues.append("comparison_support")
    else:
        # Older packs have counts in metrics. Compare only unambiguous sample/frame populations.
        if not ({"total_samples", "frames", "accepted_frames", "declared_words"} & ma.keys() & mb.keys()):
            issues.append("unknown_population")
    da, db = sa.get("protocol_data") or {}, sb.get("protocol_data") or {}
    for key in ("inspection_window", "frame_ids"):
        if da.get(key) != db.get(key):
            issues.append(key)
    return issues
