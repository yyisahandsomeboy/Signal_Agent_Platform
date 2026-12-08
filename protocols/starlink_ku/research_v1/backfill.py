"""Advance resource locations after a previously unknown unit length has been frozen."""
from collections import defaultdict
from pathlib import Path
from .coordinates import official_symbols
from .casework_v2 import MODELS,fmt
from .measurement_v2 import load

def apply(root,out,data,report,allowed,capture):
    from .followup import identity, replay, prefix_refs
    restored={g['mcs']:g for g in report['groups'] if g['status']=='recovered'}
    if not restored:return
    widths={}
    models={}
    cfg={e['mcs']:e for e in load(MODELS/'ar4ja_observed_mcs.json')['formats'] if e['mcs'] in allowed}
    for m,entry in cfg.items():widths[m]=entry['resources_per_unit']
    for m,g in restored.items():
        model=load(out/g['frozen_matrix_ref']);plan=load(out/g['frozen_plan_ref'])['proposal']
        widths[m]=plan['resources'];models[m]=(model,plan)
    existing={identity(w):w for w in report['words']}
    src=defaultdict(list)
    for w in data.get('words',[]):src[identity(w)[:3]].append(w)
    ends={};pending=defaultdict(list)
    for a in data.get('allocations',[]):
        group=(a['frame_id'],a['header_group']);aid=(*group,a['allocation_id']);m=a['mcs']
        start=a.get('resource_start')
        if start is None:start=ends.get(group)
        quantity=a.get('quantity',0);measured_end=a.get('resource_end')
        q=widths.get(m)
        proposed=None if start is None or q is None else start+q*quantity
        if proposed is not None and (proposed>a.get('envelope_end',proposed) or measured_end not in (None,proposed)):
            proposed=None
        ends[group]=measured_end if measured_end is not None else proposed
        if proposed is None or m not in widths:continue
        for w in src[aid]:
            if w.get('decode_status')=='decoded' or existing.get(identity(w),{}).get('decode_status')=='decoded':continue
            if w.get('resource_end') is not None and w.get('resource_start') is not None:continue
            j=w['word_ordinal']
            if not 0<=j<quantity:continue
            pending[m].append(dict(w,resource_start=start+j*q,resource_end=start+(j+1)*q,soft_ref=a.get('soft_ref',w.get('soft_ref'))))
    bank=None
    counts={}
    for m,words in pending.items():
        if m not in models:
            entry=cfg[m]
            if bank is None:bank=load(MODELS/'ar4ja_effective_rows.json')
            model=fmt(bank[entry['H_sha256']]);alphabet,n=official_symbols(entry['modulation'],MODELS)
            points=[None]*(1<<n)
            for x,y,code in alphabet:points[code]=[x,y]
            models[m]=model,dict(resources=widths[m],offset=0,mapping=[str(i) for i in range(n)],points=points,control='seeded_shuffle_v2')
        model,plan=models[m]
        sub=Path('relocalized-'+str(m))
        key=str((out/restored[m]['case_ref']).resolve()) if m in restored else str((out/sub).resolve())
        more=replay(root,out/sub,words,model,plan,'propagated boundary after frozen width',(key,capture))
        for w in prefix_refs(more,sub):
            w['boundary_basis']='frozen unit length propagated from a measured or independently re-established allocation boundary'
            existing[identity(w)]=w
        counts[str(m)]={'located':len(more),'verified':sum(w['decode_status']=='decoded' for w in more)}
    report['postfreeze_relocalization']=counts
    report['words']=list(existing.values())
