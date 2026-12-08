"""Resume an archive of observed UT frequency grids; no raw acquisition claims."""
import argparse
import atexit
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
import fcntl
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from .run import ROOT,PYTHON,event,save,sha

WORKER=None
def setup():
    global WORKER
    from .decode import Decoder
    WORKER=Decoder(set())
    WORKER.retry_close=True
    atexit.register(WORKER.close)

def read_row(path):
    shard=json.loads((path/'result.json').read_text());counts=shard['counts'];f=shard['frames'][0]
    return dict(frame_id=f['frame_id'],archive_frame0=f['archive_frame0'],ledger_ref=f'frames/{path.name}/result.json',
                first_crc=bool(f['first']['accepted']),second_crc=bool(f['second'] and f['second']['accepted']),
                words_declared=counts['declared'],words_attempted=counts['attempted'],words_decoded=counts['decoded'])

def decode_frame(path,inputs):
    from .decode import finish
    final=path/'result.json'
    if not final.exists():
        meta=json.loads((path/'frontend.json').read_text())
        finish(path,inputs,meta,set(),shared_decoder=WORKER,quiet=True)
    return read_row(path)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--input',required=True,type=Path)
    p.add_argument('--out',required=True,type=Path);p.add_argument('--workers',type=int,default=4)
    p.add_argument('--limit',type=int,help='Explicit prefix of the archive, for functional smoke tests')
    args=p.parse_args()
    if Path(sys.prefix).resolve()!=PYTHON.parent.parent.resolve():
        os.execv(str(PYTHON),[str(PYTHON),'-m','receiver_v1.archive',*sys.argv[1:]])
    import h5py
    if not 1<=args.workers<=12:p.error('workers must be in 1..12')
    path=args.input.resolve(strict=True); out=args.out.resolve();out.mkdir(parents=True,exist_ok=True)
    lock=(out/'archive.lock').open('a');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    with h5py.File(path,'r') as src:
        shape=src['yDataSoft'].shape
        if len(shape)!=3 or shape[1:]!=(301,1024):raise ValueError('Unexpected /yDataSoft dimensions')
        available=shape[0]
    count=available if args.limit is None else args.limit
    if not 1<=count<=available:raise ValueError('invalid frame limit')
    state=out/'archive-input.json'
    sources=['archive.py','archive_front.m','decode.py','run.py','ldpc_worker']
    src_hash=hashlib.sha256()
    cfg=ROOT/'upstream/matlab/protocol_receiver/models'
    for f in [*(Path(__file__).resolve().parent/name for name in sources),
              cfg/'ar4ja_observed_mcs.json',cfg/'ar4ja_effective_rows.json',cfg/'mcs92_joint_model.json']:
        src_hash.update(bytes.fromhex(sha(f)))
    inputs=dict(sha256=sha(path),receiver_source=src_hash.hexdigest(),grid_dataset='/yDataSoft',input_layer='observed_frequency_grid',
                archive_frames=available,frame_limit=count,format='UT published complex frequency grids')
    if state.is_file() and json.loads(state.read_text())!=inputs:
        raise ValueError('Checkpoint capture, frame limit, or receiver version differs; select a new run')
    if not state.is_file() and (out/'frames').exists():raise ValueError('Orphaned output frames; select a new run')
    save(state,inputs);frames_dir=out/'frames';frames_dir.mkdir(exist_ok=True)
    if (out/'result.json').exists():
        event(out,'resume','Archive already complete',total_frames=count);return
    rows={};submitted=set();pending={};next_save=0.
    def snapshot(force=False):
        nonlocal next_save
        now=time.monotonic()
        if force or now>=next_save:
            ordered=[rows[i] for i in sorted(rows)]
            save(out/'progress.json',dict(completed_frames=len(rows),total_frames=count,frames=ordered))
            next_save=now+1
    snapshot(True)
    matlab=os.environ.get('SIGNAL_MATLAB') or shutil.which('matlab') or '/home/yeah/Desktop/matlab/Matlab2024a/bin/matlab'
    env=dict(os.environ,IQ_ROOT=str(ROOT),IQ_WORK=str(out),IQ_MAT=str(path),IQ_LIMIT=str(count))
    workenv=multiprocessing.get_context('spawn')
    event(out,'archive','Decoding observations in /yDataSoft',total_frames=count,workers=args.workers)
    with (out/'front.log').open('a') as log:
        frontend=subprocess.Popen([matlab,'-batch','archive_front'],cwd=Path(__file__).resolve().parent,env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            with ProcessPoolExecutor(args.workers,mp_context=workenv,initializer=setup) as pool:
                while len(rows)<count:
                    rc=frontend.poll()
                    if rc not in (None,0):raise RuntimeError('MATLAB archive reader failed: '+(out/'front.log').read_text(errors='replace')[-1200:])
                    for idx in range(count):
                        if idx in rows or idx in submitted:continue
                        part=frames_dir/f'A{idx:04d}'
                        if (part/'result.json').exists():
                            rows[idx]=read_row(part)
                        elif len(pending)<2*args.workers and (part/'frontend.json').exists():
                            submitted.add(idx);pending[pool.submit(decode_frame,part,inputs)]=idx
                    if pending:
                        completed,_=wait(pending,timeout=.5,return_when=FIRST_COMPLETED)
                        for fut in completed:
                            idx=pending.pop(fut);rows[idx]=fut.result()
                            if len(rows)%25==0 or len(rows)==count:
                                event(out,'archive','Completed frame ledgers',completed_frames=len(rows),total_frames=count)
                    elif len(rows)<count:
                        if rc==0:raise RuntimeError('Frontend exited with missing frame checkpoints')
                        time.sleep(.3)
                    snapshot()
                if frontend.wait()!=0:raise RuntimeError('MATLAB archive reader failed')
        finally:
            if frontend.poll() is None:
                frontend.terminate()
                try:frontend.wait(timeout=10)
                except subprocess.TimeoutExpired:frontend.kill();frontend.wait()
    snapshot(True)
    ordered=[rows[i] for i in range(count)]
    totals=dict(frames=len(rows),declared=sum(x['words_declared'] for x in ordered),attempted=sum(x['words_attempted'] for x in ordered),decoded=sum(x['words_decoded'] for x in ordered))
    report=dict(schema_version=1,input=inputs,input_layer=inputs['input_layer'],frames=ordered,counts=totals,
                coverage=dict(available_frames=available,processed_frames=len(rows),frame_start=0,frame_end_exclusive=count,source_dataset='/yDataSoft'),
                artifacts=dict(progress='progress.json',events='events.jsonl'),per_frame_artifact_root='directory of ledger_ref')
    save(out/'result.json',report);event(out,'complete','Frequency-grid archive ledger ready',**totals)

if __name__=='__main__':main()
