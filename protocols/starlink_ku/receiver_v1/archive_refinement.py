"""Third-pass soft channel feedback on disjoint, still-unresolved UT codewords."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
import fcntl
import json
import os
from pathlib import Path
import sys
import time

from . import archive_rescue as base
from .run import ROOT, PYTHON, save, sha


def setup():
    global feedback, np
    base.setup()
    import numpy as np
    import recover_ut_ldpc_feedback as feedback


def key(w):
    return (w['header_group'],w['allocation_id'],w['word_ordinal'],w['mcs'])


def read(path):return json.loads(path.read_text())


def process(shard, prior, out):
    fid=shard.name
    target=out/'frames'/fid/'result.json'
    if target.exists():return read(target)['counts']
    target.parent.mkdir(parents=True,exist_ok=True)
    old=read(shard/'result.json')['words']
    newly=read(prior/'frames'/fid/'result.json')['words']
    previous={key(w) for w in newly}
    todo=[w for w in old if w.get('profile_status')=='known' and w['decode_status']=='failed' and key(w) not in previous]
    counts=dict(attempted=len(todo),recovered=0)
    words=[]
    if todo:
        grid=np.memmap(base.scoped(shard,todo[0]['soft_ref']),dtype='<c8',mode='r')
        training=base.training_words(shard,old)
        newtrain=base.training_words(prior,newly)
        for width,units in newtrain.items():training[width].extend(units)
        gain,_=base.operators.frame_channel(grid,training)
    for w in todo:
        m=w['mcs'];p=base.profile(m);r=w['resource_start'];end=w['resource_end']
        if end-r!=p.q or not 0<=r<end<=len(grid):raise ValueError("invalid source interval")
        result,left=feedback.attempt(base.worker,p,grid,gain,training,r,None,r+w['word_ordinal'])
        if result is None:continue
        raw,stats=result
        word=p.encode(raw)
        plain=base.operators.gain_calibrate(grid[r:end],p.points)
        plain_llr=p.llr(-abs(plain[:,None]-p.points)**2/.04)
        signed=float(np.where(word,-plain_llr,plain_llr).mean())
        if signed<=0 or stats['observed_parity_hard_agreement']<.88:continue
        record={k:w[k] for k in ('frame_id','header_group','allocation_id','word_ordinal','mcs','resource_start','resource_end')}
        tag=f"{w['header_group']}-{w['allocation_id']}-{w['word_ordinal']}"
        for name,bits in [('codeword',word),('info',word[:p.k])]:
            path=target.parent/(tag+'-'+name+'.bin')
            np.packbits(bits,bitorder='big').tofile(path)
            record[name+'_ref']=str(path.relative_to(out))
        record.update(stats,mean_signed_llr=signed,mean_signed_llr_basis='original observed grid with blind scalar gain',
                      evidence_role='known_profile_third_pass',decode_status='decoded',bit_order='msb0',
                      codeword_bit_length=p.n,info_bit_length=p.k,matrix_ref=w['matrix_ref'],initial_syndrome=w.get('initial_syndrome'))
        words.append(record);counts['recovered']+=1
    save(target,dict(frame_id=fid,counts=counts,words=words))
    return counts


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receiver-dir',required=True,type=Path);p.add_argument('--prior',required=True,type=Path)
    p.add_argument('--out',required=True,type=Path);p.add_argument('--workers',type=int,default=12)
    p.add_argument('--max-affected-frames',type=int)
    args=p.parse_args()
    if Path(sys.prefix).resolve()!=PYTHON.parent.parent.resolve():
        env=dict(os.environ,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
        os.execve(str(PYTHON),[str(PYTHON),'-m','receiver_v1.archive_refinement',*sys.argv[1:]],env)
    if not 1<=args.workers<=24 or args.max_affected_frames is not None and args.max_affected_frames<1:p.error('invalid arguments')
    work=args.receiver_dir.resolve(strict=True);prior=args.prior.resolve(strict=True);out=args.out.resolve()
    if any(out.is_relative_to(p) or p.is_relative_to(out) for p in (work,prior)):raise ValueError('separate output directory required')
    out.mkdir(parents=True,exist_ok=True)
    lock=(out/'refine.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    first=read(work/'result.json');second=read(prior/'report.json')
    a,b=sha(work/'result.json'),sha(prior/'report.json')
    if first.get('coverage',{}).get('source_dataset')!='/yDataSoft' or second.get('source_sha256')!=a:
        raise ValueError("second pass does not belong to this observed-grid baseline")
    if (prior/'verification.json').is_file() and read(prior/'verification.json')['second_pass_report_sha256']!=b:
        raise ValueError("second-pass verification fingerprint mismatch")
    affected=[]
    for ref in first['frames']:
        shard=base.scoped(work,ref['ledger_ref']).parent
        n=read(prior/'frames'/shard.name/'result.json')['counts']
        if n['attempted']>n['recovered']:
            affected.append(shard)
            if len(affected)==args.max_affected_frames:break
    deps=[Path(__file__),Path(__file__).resolve().parent/'archive_rescue.py',Path(__file__).resolve().parent/'ldpc_worker',
          ROOT/'upstream/tools/recover_ut_ldpc_archive.py',ROOT/'upstream/tools/recover_ut_ldpc_feedback.py']
    fp=out/'manifest.json';manifest=dict(first_pass=a,second_pass=b,dependencies={str(x.relative_to(ROOT)):sha(x) for x in deps},
        frame_limit=args.max_affected_frames,affected_frames=len(affected),method='frozen upstream soft channel feedback with known-code observations from first and second passes, no payload prior')
    if fp.exists() and read(fp)!=manifest:raise ValueError("existing third-pass inputs or methods differ")
    save(fp,manifest);counts=Counter();start=time.monotonic()
    with ProcessPoolExecutor(max_workers=args.workers,initializer=setup) as pool:
        fs=[pool.submit(process,shard,prior,out) for shard in affected]
        for j,f in enumerate(as_completed(fs),1):
            counts.update(f.result())
            if j%10==0 or j==len(fs):
                pg=dict(completed_affected_frames=j,total_affected_frames=len(fs),**counts,elapsed_seconds=time.monotonic()-start)
                save(out/'progress.json',pg);print(json.dumps(pg),flush=True)
    words=[]
    for shard in affected:words.extend(read(out/'frames'/shard.name/'result.json')['words'])
    by_mcs=Counter(w['mcs'] for w in words)
    used={(w['frame_id'],key(w)) for w in second['words']}
    if any((w['frame_id'],key(w)) in used for w in words):raise ValueError("third-pass duplicates a verified second-pass word")
    save(out/'report.json',dict(input_layer='observed_frequency_grid',counts=counts,words=words,
        recovered_by_mcs=by_mcs,source_sha256=a,second_pass_sha256=b,bit_packing='MSB-first systematic and transmitted parity'))
    from .check_archive_rescue import verify
    print(json.dumps(verify(work,out)),flush=True)


if __name__=='__main__':main()
