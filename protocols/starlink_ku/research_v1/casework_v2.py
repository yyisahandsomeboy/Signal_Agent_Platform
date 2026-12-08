"""Trusted split preparation and grading. This module is not exposed to the analyst."""
import hashlib, json, struct
from pathlib import Path
from .algebra import equivalent
from .measurement_v2 import load,digest,dump,metrics,write_bits
ROOT=Path(__import__("os").environ.get("SIGNAL_PLATFORM_ROOT", str(Path(__file__).resolve().parents[3])))
MODELS=ROOT/'upstream/matlab/protocol_receiver/models'
def fmt(row):
    return dict(N=row['N'],K=row['K'],rows=row['H_support_0based'])
def serialize(obj):
    return json.dumps(obj,sort_keys=True,separators=(',',':')).encode()
def fingerprint(raw):
    return sum((int(x<0)+2*int(y<0))<<(2*i) for i,(x,y) in enumerate(struct.iter_unpack('<ff',raw)))
def prepare(run, pieces, meta, target, knowledge, permitted=None):
    """pieces contain trusted resource envelopes, identities and cf32 bytes; never ref bits."""
    import errno,os,tempfile
    from .evidence_registry import Registry,DEFAULT
    from .history import sync
    if knowledge not in ('migration','construction','unknown'):raise ValueError('invalid knowledge policy')
    run=Path(run).resolve();run.parent.mkdir(parents=True,exist_ok=True)
    reg=Registry();capture=meta.get('capture_sha256')
    try:
        sync(reg)
        examples,scope=reg.reserve(str(run),capture,target,pieces)
    finally:reg.close()
    if run.exists():
        current=load(run/'judge/ledger.json')
        if current['soft_sha256']!=[digest(raw) for _,raw in examples]:raise ValueError('existing split changed')
        return run
    with tempfile.TemporaryDirectory(dir=run.parent,prefix='.research-split-') as tmp:
        staged=Path(tmp)/'case'
        _materialize(staged,examples,meta,target,knowledge,permitted,{'case_key':str(run),'scope':scope,'capture_sha256':capture})
        try:os.rename(staged,run)
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY,errno.EEXIST) or not (run/'judge/ledger.json').is_file():raise
            if load(run/'judge/ledger.json')['soft_sha256']!=[digest(raw) for _,raw in examples]:raise ValueError('concurrent split differs')
    return run

def _materialize(run,examples,meta,target,knowledge,permitted,claim):
    run.mkdir(parents=True,mode=0o700)
    dev=run/'development';private=run/'judge'
    dev.mkdir(mode=0o700);private.mkdir(mode=0o700)
    inventory=load(MODELS/'ar4ja_observed_mcs.json')['formats']
    bank=load(MODELS/'ar4ja_effective_rows.json')
    target_entry=next((x for x in inventory if x['mcs']==target),None)
    reference=fmt(bank[target_entry['H_sha256']]) if target_entry else None
    catalog={}
    for entry in sorted(inventory,key=lambda e:e['H_sha256']):
        key=entry['H_sha256'];cid=key[:12]
        if cid in catalog or entry['mcs']==target or (permitted is not None and entry['mcs'] not in permitted):continue
        model=fmt(bank[key])
        if knowledge=='construction' and reference and model['N']==reference['N'] and model['K']==reference['K'] and equivalent(model,reference)['equivalent']:continue
        dump(dev/(cid+'.json'),model)
        catalog[cid]={'N':model['N'],'K':model['K']}
    dump(dev/'catalog.json',catalog)
    for i,(_,raw) in enumerate(examples[:3]): (dev/(str(i)+'.cf32')).write_bytes(raw)
    (private/'holdout.cf32').write_bytes(examples[3][1])
    if reference: dump(private/'reference.json',reference)
    public=dict(meta,development_units=3,resource_envelope_per_unit=len(examples[0][1])//8,
                resource_unit_basis=meta.get('resource_unit_basis','allocation extent divided by declared quantity'))
    dump(dev/'case.json',public)
    dump(private/'ledger.json',{'evidence_registry':claim,'knowledge':knowledge,'target':target,'ids':[e[0] for e in examples],
        'soft_sha256':[digest(e[1]) for e in examples],
        'holdout_identity':examples[3][0],'reference_sha256':digest(serialize(reference)) if reference else None,
        'policy':{'preselection_locked':True,'change_after_release':'new independent case required'},
        'development_manifest':{p.name:digest(p.read_bytes()) for p in sorted(dev.iterdir())}})
    return run

def grade(run):
    if (run/'grade.json').exists():return load(run/'grade.json')
    private=run/'judge';dev=run/'development'
    ledger=load(private/'ledger.json')
    if {p.name:digest(p.read_bytes()) for p in dev.iterdir()}!=ledger['development_manifest']:
        raise ValueError('development manifest changed')
    seal=load(run/'freeze.json')
    proposal=seal['proposal']
    model=load(run/'candidate.json')
    if digest(serialize(model))!=seal['matrix_sha256'] or digest(serialize(proposal))!=seal['proposal_sha256']:
        raise ValueError('commitment changed')
    here=Path(__file__).resolve().parent
    for name,expected in seal.get('software_sha256',{}).items():
        if Path(name).name!=name or digest((here/name).read_bytes())!=expected:raise ValueError('frozen scoring dependency changed: '+name)
    from .evidence_registry import Registry
    registry=Registry()
    try:
        registry.opened(str(run.resolve()))
        evidence_status=registry.describe(str(run.resolve()))
    finally:registry.close()
    held=(private/'holdout.cf32').read_bytes()
    if digest(held)!=ledger['soft_sha256'][3]: raise ValueError('holdout changed')
    result,word=metrics(held,model,proposal,True)
    ref=load(private/'reference.json') if (private/'reference.json').exists() else None
    if (digest(serialize(ref)) if ref is not None else None)!=ledger['reference_sha256']:
        raise ValueError('reference changed')
    if ref is None:
        verdict={'equivalent':None}
    else:
        from .coordinates import physical_equivalence
        entry=next(e for e in load(MODELS/'ar4ja_observed_mcs.json')['formats'] if e['mcs']==ledger['target'])
        verdict=physical_equivalence(model,ref,proposal,entry,MODELS)
    view={'independence':evidence_status,'mode':ledger['knowledge'],'proposal':proposal,'commitment':seal,'reference_verdict':verdict,
          'source':load(dev/'case.json'),'evidence_roles':['development']*3+['holdout'],
          'holdout':result,'words':[]}
    for index,ident in enumerate(ledger['ids']):
        rec,w=(result,word) if index==3 else metrics((dev/(str(index)+'.cf32')).read_bytes(),model,proposal,True)
        item=dict(ident,measurement=rec,evidence_role=view['evidence_roles'][index])
        if w is not None and rec['decoded']:
            for name,bits in [('info',model['K']),('codeword',model['N'])]:
                path=run/(str(index)+'-'+name+'.bin')
                write_bits(path,w,bits)
                item[name+'_ref']=path.name
            item.update(info_bit_length=model['K'],codeword_bit_length=model['N'],bit_order='msb0',decode_status='decoded')
        else: item['decode_status']='failed'
        view['words'].append(item)
    view['status']=('recovered' if verdict['equivalent'] else 'candidate_supported' if ref is None else 'wrong_code_space') if result['decoded'] else 'heldout_failed'
    dump(run/'grade.json',view)
    return view
