"""Trusted code-space level masking before the receiver ever opens a capture."""
from .algebra import equivalent
from .casework_v2 import MODELS,fmt
from .measurement_v2 import load
def receiver_mask(policy):
    hide={int(m) for m in policy.get('hide_mcs',[])}
    groups=policy.get('groups',{})
    catalog=load(MODELS/'ar4ja_observed_mcs.json')['formats']
    by_id={e['mcs']:e for e in catalog}
    bank=None
    result=set(hide)
    for target in hide:
        source=by_id.get(target)
        if groups.get(str(target),'construction')!='construction' or source is None:continue
        for e in catalog:
            if e['mcs'] in result or (e['N'],e['K'])!=(source['N'],source['K']):continue
            h1,h2=e['H_sha256'],source['H_sha256']
            if h1==h2:result.add(e['mcs']);continue
            if bank is None:bank=load(MODELS/'ar4ja_effective_rows.json')
            if equivalent(fmt(bank[h1]),fmt(bank[h2]))['equivalent']:result.add(e['mcs'])
    return sorted(result)


def freeze_policy(manifest, out_dir):
    """Bind the run to one effective mask before any samples are processed."""
    from core.contracts import atomic_write_json

    capture = manifest["capture"]
    options = manifest.get("options") or {}
    targets = options.get("hide_mcs", [])
    groups = options.get("groups", {})
    if not isinstance(targets, list) or any(type(m) is not int or m < 0 for m in targets):
        raise ValueError("hide_mcs must be a list of nonnegative MCS identifiers")
    if not isinstance(groups, dict) or set(groups) - {str(m) for m in targets}:
        raise ValueError("groups must refer only to declared hide_mcs targets")
    if any(kind not in ("construction", "migration") for kind in groups.values()):
        raise ValueError("invalid trial type")
    if targets and (manifest.get("parent_run_id") or capture.get("input_level") != "raw_iq"):
        raise ValueError("masked trials require a fresh time-domain reception")
    if targets and (options.get("skip_research") or options.get("skip_judge")):
        raise ValueError("masked trials must include research and verification")

    construction = {m for m in targets if groups.get(str(m), "construction") == "construction"}
    migration = set(targets) - construction
    blocked = set(receiver_mask({"hide_mcs": sorted(construction)})) if construction else set()
    if blocked & migration:
        raise ValueError("construction and migration cannot share a code space")
    effective = sorted(blocked | migration)
    policy = {
        "capture_sha256": capture["sha256"],
        "targets": sorted(set(targets)),
        "hide_mcs": effective,
        "groups": {str(m): "migration" if m in migration else "construction" for m in effective},
    }
    path = out_dir / "private-policy.json"
    if path.exists():
        if load(path) != policy:
            raise ValueError("frozen knowledge policy changed; submit a new run")
    else:
        atomic_write_json(path, policy)
    return policy
