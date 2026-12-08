"""Retry failed known-code UT words using measured grids and first-pass verified neighbours."""
import argparse
import atexit
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys

from .run import PYTHON, ROOT, save, sha


def setup():
    global np, bank, points, worker, profiles, operators
    import numpy as np
    sys.path.insert(0,str(ROOT/'upstream/tools'))
    import recover_ut_ldpc_archive as operators
    bank=operators.Codes()
    points=operators.alphabets()
    worker=operators.Worker(Path(__file__).resolve().parent/'ldpc_worker')
    profiles={}
    atexit.register(worker.close)


def profile(mcs):
    if mcs not in profiles:
        conf=bank.formats[mcs]
        profiles[mcs]=operators.Profile(mcs,bank,points[conf['modulation']])
    return profiles[mcs]


def scoped(parent,name):
    dest=(parent/name).resolve()
    if not dest.is_relative_to(parent):raise ValueError("artifact path escaped the receiver directory")
    return dest


def training_words(shard,rows):
    """Verified observed siblings, sampled by allocation, converted to constellation symbols."""
    grouped=defaultdict(list)
    for w in rows:
        if w['decode_status']=='decoded' and w.get('reencoded') and w.get('final_syndrome')==0:
            grouped[(w['header_group'],w['allocation_id'],w['mcs'])].append(w)
    train=defaultdict(list)
    for (_,_,mcs),items in grouped.items():
        conf=bank.formats[mcs];alphabet=points[conf['modulation']]
        width=len(alphabet).bit_length()-1
        for w in items[::max(1,(len(items)+7)//8)]:
            code=np.unpackbits(np.fromfile(scoped(shard,w['codeword_ref']),dtype='u1'),bitorder='big')[:conf['N']]
            complete=conf['N']//width
            ideals=alphabet[code[:complete*width].reshape(complete,width)@(1<<np.arange(width))]
            start=w['resource_start']
            train[width].append((start+np.arange(0,complete,3),ideals[::3]))
    return train


def retry(shard,out):
    fid=shard.name
    result=out/'frames'/fid/'result.json'
    if result.is_file():
        return json.loads(result.read_text())['counts']
    result.parent.mkdir(parents=True,exist_ok=True)
    data=json.loads((shard/'result.json').read_text())
    todo=[w for w in data['words'] if w.get('profile_status')=='known' and w['decode_status']=='failed']
    changed=[]
    counts=Counter(attempted=len(todo),recovered=0)
    if todo:
        grid=np.memmap(scoped(shard,todo[0]['soft_ref']),dtype='<c8',mode='r')
        train=training_words(shard,data['words'])
        gain,_=operators.frame_channel(grid,train)
    for source in todo:
        mcs=source['mcs']
        spec=profile(mcs)
        start,end=source['resource_start'],source['resource_end']
        if end-start!=spec.q or not 0<=start<end<=len(grid):raise ValueError("invalid resource span")
        pos=np.arange(start,end)
        nearby=train.get(spec.width,())
        nearby=sorted(nearby,key=lambda item:abs(item[0].mean()-start))[:8]
        local={spec.width:nearby} if nearby else {}
        metric,_=operators.metric(spec,pos,grid,gain,local,slope=True,frequency_noise=True)
        seed=int(start+source['word_ordinal'])
        settings=('observed_local_channel_sparse',True,45,0,True,0,1.,.84)
        answer,left=worker.decode(spec,metric,None,settings,seed)
        if not answer:
            settings=('observed_local_joint_demapper',True,36,5,True,0,1.12,.88)
            answer,left=worker.decode(spec,metric,None,settings,seed)
        if not answer:continue
        raw,stats=answer
        if not stats['reencoded'] or stats['final_syndrome']!=0 or stats['observed_parity_hard_agreement']<.88:continue
        word=spec.encode(raw)
        llr=spec.llr(metric)
        weighted=float(np.mean(np.where(word,-llr,llr)))
        if weighted<=0:continue
        tag=f"{source['header_group']}-{source['allocation_id']}-{source['word_ordinal']}"
        record={k:source[k] for k in ('frame_id','header_group','allocation_id','word_ordinal','mcs','resource_start','resource_end')}
        for name,bits in [('codeword',word),('info',word[:spec.k])]:
            target=result.parent/(tag+'-'+name+'.bin')
            np.packbits(bits,bitorder='big').tofile(target)
            record[name+'_ref']=str(target.relative_to(out))
        record.update(stats,mean_signed_llr=weighted,evidence_role='known_profile_second_pass',decode_status='decoded',
                      bit_order='msb0',codeword_bit_length=spec.n,info_bit_length=spec.k,
                      matrix_ref=bank.formats[mcs]['H_sha256'],initial_syndrome=source.get('initial_syndrome'),
                      first_pass_syndrome=source.get('final_syndrome'),calibration_groups=len(nearby))
        changed.append(record);counts['recovered']+=1
    save(result,dict(frame_id=fid,counts=counts,words=changed))
    return counts


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receiver-dir',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--workers',type=int,default=8)
    p.add_argument('--max-frames',type=int)
    args=p.parse_args()
    if Path(sys.prefix).resolve()!=PYTHON.parent.parent.resolve():
        env=dict(os.environ,OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
        os.execve(str(PYTHON),[str(PYTHON),'-m','receiver_v1.archive_rescue',*sys.argv[1:]],env)
    src=args.receiver_dir.resolve(strict=True)
    out=args.out.resolve()
    if src==out or out.is_relative_to(src):raise ValueError('second pass requires separate output directory')
    if not 1<=args.workers<=24 or args.max_frames is not None and args.max_frames<1:p.error('invalid workers or frame limit')
    baseline=json.loads((src/'result.json').read_text())
    if baseline.get('coverage',{}).get('source_dataset')!='/yDataSoft':raise ValueError('expected approved observed UT grid ledger')
    shards=[scoped(src,frame['ledger_ref']).parent for frame in baseline['frames']]
    if args.max_frames:shards=shards[:args.max_frames]
    out.mkdir(parents=True,exist_ok=True)
    lock=(out/'rescue.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    code_files=[Path(__file__),Path(__file__).resolve().parent/'ldpc_worker',ROOT/'upstream/tools/recover_ut_ldpc_archive.py']
    manifest=dict(schema_version=1,source_sha256=sha(src/'result.json'),first_pass_input=baseline['input'],
                  dependencies={str(p.relative_to(ROOT)):sha(p) for p in code_files},frames=len(shards),
                  policy='verified siblings from this run; no external payloads, hard-symbol archive or oracle')
    fp=out/'manifest.json'
    if fp.is_file() and json.loads(fp.read_text())!=manifest:raise ValueError('prior checkpoint source or version differs')
    save(fp,manifest)
    counts=Counter()
    with ProcessPoolExecutor(max_workers=args.workers,initializer=setup) as pool:
        futures=[pool.submit(retry,path,out) for path in shards]
        for i,f in enumerate(as_completed(futures),1):
            counts.update(f.result())
            if i%20==0 or i==len(shards):
                progress=dict(completed_frames=i,total_frames=len(shards),**counts)
                save(out/'progress.json',progress)
                print(json.dumps(progress),flush=True)
    words=[]
    for shard in shards:
        words.extend(json.loads((out/'frames'/shard.name/'result.json').read_text())['words'])
    by_mcs=Counter(w['mcs'] for w in words)
    save(out/'report.json',dict(input_layer='observed_frequency_grid',counts=counts,words=words,recovered_by_mcs=by_mcs,
                                 bit_packing='MSB-first systematic and transmitted parity',source_sha256=manifest['source_sha256']))
    print(json.dumps(dict(counts=counts,recovered_by_mcs=by_mcs)))

if __name__=='__main__':main()
