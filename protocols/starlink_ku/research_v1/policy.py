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
