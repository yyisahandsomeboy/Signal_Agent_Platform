"""Second-pass coordinator for the protected receiver ledger. Run from project root."""
import argparse, collections, fcntl, json, os, threading, time
from pathlib import Path
from .casework_v2 import prepare, MODELS, fmt, serialize
from .measurement_v2 import digest,dump,load,metrics,write_bits
from .harness import run
from .algebra import equivalent
from .evidence_registry import Registry, NoFreshHoldout

KEY=('frame_id','header_group','allocation_id','word_ordinal')
def identity(w):return tuple(w.get(k) for k in KEY)
def ident(w):return {k:w.get(k) for k in (*KEY,'mcs','resource_start','resource_end')}
def raw_for(root,w):
    start,end=w.get('resource_start'),w.get('resource_end')
    if type(start)!=int or type(end)!=int or not 0<=start<end or end-start>32768:
        raise ValueError('missing or unsupported resource boundary')
    ref=w.get('soft_ref')
    if not isinstance(ref,str):raise ValueError('missing complex soft grid')
    path=(root/ref).resolve()
    if not path.is_relative_to(root) or not path.is_file():raise ValueError('soft grid unavailable')
    with path.open('rb') as stream:
        stream.seek(start*8)
        raw=stream.read((end-start)*8)
    if len(raw)!=(end-start)*8:raise ValueError('resource interval outside soft grid')
    return raw
def resolve_units(words,allocs):
    for original in words:
        w=dict(original);a=allocs.get(identity(w)[:3],{})
        if w.get('profile_status') is None:w['profile_status']=a.get('profile_status')
        if not w.get('soft_ref'):w['soft_ref']=a.get('soft_ref')
        if w.get('resource_start') is None or w.get('resource_end') is None:
            lo,hi=a.get('resource_start'),a.get('resource_end')
            qty=a.get('quantity',a.get('announced_quantity'))
            if type(qty)==int and qty>0 and type(lo)==int and type(hi)==int and hi>lo and (hi-lo)%qty==0:
                base=a.get('word_ordinal_base',0)
                i=w['word_ordinal']-base
                if 0<=i<qty:
                    q=(hi-lo)//qty;w.update(resource_start=lo+q*i,resource_end=lo+q*(i+1),boundary_basis='equal-unit hypothesis from measured allocation bounds')
        yield w
def prefix_refs(rows,prefix):
    for w in rows:
        result=dict(w)
        for key in ('codeword_ref','info_ref'):
            if key in result:result[key]=str(prefix/result[key])
        yield result
def replay(root,out,items,model,plan,origin,evidence_context=None):
    out.mkdir(exist_ok=True)
    result=[]
    for w in items:
        rec=dict(ident(w),evidence_role='postfreeze_reuse',origin=origin)
        try:
            obs=raw_for(root,w)
            if evidence_context:
                registry=Registry()
                try:ready=registry.score(evidence_context[0],evidence_context[1],w['mcs'],w,obs)
                finally:registry.close()
                if not ready:
                    rec.update(decode_status='deferred_holdout',reason='independent holdout reserved by a concurrent research case')
                    result.append(rec);continue
            reading,bits=metrics(obs,model,plan,True)
            rec['measurement']=reading
            if not reading['decoded'] or bits is None:raise ValueError('frozen model failed on observations; cross-frame review')
            for nm,width in [('info',model['K']),('codeword',model['N'])]:
                dest=out/(digest(serialize(identity(w)))[:20]+'-'+nm+'.bin')
                write_bits(dest,bits,width);rec[nm+'_ref']=dest.name
            rec.update(decode_status='decoded',info_bit_length=model['K'],codeword_bit_length=model['N'],bit_order='msb0')
        except (ValueError,OSError) as exc:rec.update(decode_status='failed',reason=str(exc),review_required=True)
        result.append(rec)
    return result
def run_all(root,out,policy,prior):
    root=root.resolve();out=out.resolve();out.mkdir(parents=True,exist_ok=True)
    index=root/'research-index.json'
    data=load(index if index.exists() else root/'result.json');input_state=root/'receiver-input.json'
    if policy.get('capture_sha256') and input_state.is_file() and policy['capture_sha256']!=load(input_state)['sha256']:
        raise ValueError('knowledge policy does not match capture')
    from .policy import receiver_mask
    hidden=set(policy.get('hide_mcs',[]))
    blocked=set(receiver_mask(policy))
    if blocked and input_state.is_file() and not blocked.issubset(set(load(input_state).get('hidden_mcs',[]))):
        raise ValueError('receiver did not mask all targets and code-space aliases before deriving resource boundaries')
    allcodes={x['mcs'] for x in load(MODELS/'ar4ja_observed_mcs.json')['formats']}
    allowed=set(policy.get('allowed_mcs',allcodes))-blocked
    groupspec=policy.get('groups',{})
    config={'receiver_index_sha256':digest((index if index.exists() else root/'result.json').read_bytes()),
            'policy':policy,'prior':prior}
    config_file=out/'followup-input.json'
    if config_file.exists() and load(config_file)!=config:raise ValueError('output is already bound to another receiver result or knowledge policy')
    if not config_file.exists():dump(config_file,config)
    allocs={tuple(a.get(k) for k in KEY[:3]):a for a in data.get('allocations',[])}
    groups=collections.defaultdict(list)
    for w in resolve_units(data.get('words',[]),allocs):
        if w.get('mcs') is None:continue
        if w['mcs'] in hidden or w.get('profile_status')=='unknown' or w.get('decode_status') not in ('decoded','verified','passed','success'):
            groups[w['mcs']].append(w)
    report={'groups':[],'words':[],'input_layer':'receiver-generated complex resource grids'}
    log=out/'events.jsonl'
    def event(stage,detail,**kw):
        with log.open('a') as stream:stream.write(json.dumps(dict(time=time.time(),stage=stage,detail=detail,**kw),ensure_ascii=False)+'\n')
    if not log.exists():log.touch()
    meta_file=root.parent/'manifest.json'
    capture=(load(input_state).get('sha256') if input_state.is_file() else None) or (
        load(meta_file).get('input_sha256') if meta_file.is_file() else None) or data.get('input',{}).get('sha256') or policy.get('capture_sha256')
    for target,items in groups.items():
        entry={'mcs':target,'announced':len(items),'status':'unresolved'};report['groups'].append(entry)
        unknown=target in hidden or any(w.get('profile_status')=='unknown' for w in items)
        previous=prior.get(str(target)) if not hidden else None
        locs=[]
        for w in items:
            try:raw_for(root,w);locs.append(w)
            except ValueError:pass
        entry['located']=len(locs)
        if previous and locs:
            model=load(previous['matrix_path']);plan=load(previous['plan_path']);plan=plan.get('proposal',plan)
            prior_dir=Path('previous-'+str(target));results=replay(root,out/prior_dir,locs,model,plan,previous['origin_run'],(str((out/prior_dir).resolve()),capture))
            found={identity(w) for w in results if w['decode_status']=='decoded'}
            entry['previous_reuse']={'origin':previous['origin_run'],'passed':len(found),'failed':len(results)-len(found)}
            report['words'].extend(prefix_refs(results,prior_dir))
            if len(found)==len(items):entry['status']='previous_model_verified';continue
            items=[w for w in items if identity(w) not in found];locs=[w for w in locs if identity(w) not in found]
        if not unknown:
            entry.update(status='known_reuse_failure',reason='known-profile failures require cross-frame review',review_required=True)
            event('cross_frame_review',entry['reason'],mcs=target,count=len(items))
            continue
        mode=groupspec.get(str(target),'construction' if target in hidden else 'unknown')
        sub=Path('mcs-'+str(int(target)));case=out/sub
        for w in items:
            if w not in locs:report['words'].append(dict(ident(w),decode_status='unlocated',reason='resource boundary or usable soft observation unavailable'))
        if len(locs)<4:
            entry.update(status='waiting_for_observations',reason='fewer than 4 located resource units; preserve uncertain boundaries')
            event('research_pending',entry['reason'],mcs=target);continue
        try:
            replaying=(case/'grade.json').exists()
            if not case.exists():
                prepare(case,((ident(w),raw_for(root,w)) for w in locs),{'capture_sha256':capture,'input_layer':'receiver grid','announced_units':len(items),'observed_mcs':target,'resource_unit_basis':'measured resource interval or equal units between allocation bounds'},target,mode,allowed)
            dump(out/'progress.json',report);event('research_start','DSH investigating the development observations',mcs=target,case_ref=str(sub))
            stop=threading.Event()
            def forward():
                file=case/'events.jsonl'
                forwarded=[json.loads(l) for l in log.read_text().splitlines() if l.strip()]
                n=max((e.get('step',0) for e in forwarded if e.get('mcs')==target and e.get('stage')=='model_tool'),default=0)
                while True:
                    lines=file.read_text().splitlines() if file.exists() else []
                    for line in lines[n:]:
                        try:receipt=json.loads(line)
                        except ValueError:break
                        event('model_tool',receipt.get('reason',''),mcs=target,**{k:v for k,v in receipt.items() if k not in ('time','reason')})
                        n+=1
                    if stop.wait(.75) and (not file.exists() or n>=len(file.read_text().splitlines())):break
            thread=threading.Thread(target=forward,daemon=True);thread.start()
            try:g=run(case,timeout=max(30,min(3600,int(os.getenv('IQ_RESEARCH_TIMEOUT','1200')))))
            finally:stop.set();thread.join(timeout=3)
            entry.update(status=g['status'],case_ref=str(sub),grade_ref=str(sub/'grade.json'),
                         frozen_matrix_ref=str(sub/'candidate.json'),frozen_plan_ref=str(sub/'freeze.json'),
                         reference_verdict=g['reference_verdict'])
            from .history import sync
            with_registry=Registry()
            try:
                sync(with_registry)
                proof=with_registry.describe(str(case.resolve()))
            finally:with_registry.close()
            proof['invocation']='replay' if replaying else 'validation'
            proof['new_independent_holdouts_this_invocation']=int(proof['status']=='fresh_reserved' and not replaying and proof['holdout_opened'])
            entry['independence']=proof
            scored=list(prefix_refs(g['words'],sub))
            if g['status']!='recovered':
                for w in scored:
                    if w.get('decode_status')=='decoded':w['decode_status']='candidate_only'
            report['words'].extend(scored)
            used={identity(w) for w in g['words']}
            if g['status'] in ('recovered','candidate_supported'):
                rest=[w for w in locs if identity(w) not in used]
                more=replay(root,case/'reuse',rest,load(case/'candidate.json'),g['proposal'],str(sub),(str(case.resolve()),capture))
                if g['status']=='candidate_supported':
                    for row in more:
                        if row['decode_status']=='decoded':row['decode_status']='candidate_only'
                report['words'].extend(prefix_refs(more,sub/'reuse'))
                entry['later_reuse']={'attempted':len(more),'failed':sum(w['decode_status']!='decoded' for w in more)}
                if entry['later_reuse']['failed']:entry['review_required']=True
            event('research_grade',g['status'],mcs=target,grade_ref=entry['grade_ref'])
        except NoFreshHoldout as exc:
            entry.update(status='waiting_for_new_evidence',reason=str(exc),independence={'fresh_count':0,'new_independent_holdouts_this_invocation':0})
            event('research_pending',entry['reason'],mcs=target)
        except (ValueError,OSError,RuntimeError) as exc:
            entry.update(status='pending_review',reason=str(exc)[:240],case_ref=str(sub));event('research_pending',entry['reason'],mcs=target)
    from .backfill import apply
    apply(root,out,data,report,allowed,capture)
    dump(out/'report.json',report)
    event('research_complete','Frozen results and unresolved groups published',groups=len(report['groups']),word_updates=len(report['words']))
    return report
def main():
    p=argparse.ArgumentParser();p.add_argument('--receiver-dir',required=True,type=Path);p.add_argument('--out',required=True,type=Path)
    a=p.parse_args();os.umask(0o077)
    def env_json(k):return load(Path(os.environ[k])) if os.environ.get(k) else {}
    a.out.mkdir(parents=True,exist_ok=True)
    with (a.out/'followup.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        run_all(a.receiver_dir,a.out,env_json('IQ_RESEARCH_POLICY'),env_json('IQ_VERIFIED_MODELS'))
if __name__=='__main__':main()
