"""Whole-capture receiver. Worker dependencies are isolated from DSH's Python."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__import__("os").environ.get("SIGNAL_PLATFORM_ROOT", str(Path(__file__).resolve().parents[3])))
PYTHON = Path(__file__).resolve().parent / '.venv/bin/python'

def save(path, value):
    temp = path.with_suffix(path.suffix + '.part')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    temp.replace(path)

def event(out, stage, detail, **fields):
    item = dict(time=time.time(),stage=stage,detail=detail,**fields)
    with (out/'events.jsonl').open('a') as stream:
        stream.write(json.dumps(item,ensure_ascii=False)+'\n')
    print(json.dumps(item,ensure_ascii=False),flush=True)

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for part in iter(lambda:stream.read(1<<20),b''):
            h.update(part)
    return h.hexdigest()

def convert(src, fmt, dest):
    import itertools
    import numpy as np
    count=0
    with src.open('rb') as stream,dest.open('wb') as target:
        if fmt=='csv-iq':
            line=stream.readline()
            head=line.decode('utf-8-sig').strip().lower()
            if head in {'i_data,q_data','i,q','real,imag'}: rows_iter=stream
            else:
                try:
                    fields=head.split(',')
                    if len(fields)!=2 or not all(np.isfinite(float(x)) for x in fields):raise ValueError
                except ValueError as exc:raise ValueError('Expected numeric I,Q pairs or an I,Q header') from exc
                rows_iter=itertools.chain([head.encode('ascii')],stream)
            while True:
                rows=list(itertools.islice(rows_iter,131072))
                if not rows:break
                z=np.loadtxt(rows,delimiter=',',dtype='<f4',ndmin=2)
                if z.shape[1]!=2 or len(z)!=len(rows) or not np.isfinite(z).all():
                    raise ValueError('invalid CSV IQ')
                z.tofile(target);count+=len(z)
        else:
            dtype={'ci16le':'<i2','cf32le':'<f4','ci16be':'>i2','cf32be':'>f4','ci16le-qi':'<i2','cf32le-qi':'<f4'}[fmt]
            while part:=stream.read(4<<20):
                z=np.frombuffer(part,dtype=dtype).reshape(-1,2)
                if z.dtype.kind=='i':z=z.astype('<f4')/32768.
                if not np.isfinite(z).all():raise ValueError('nonfinite raw IQ')
                if fmt.endswith('-qi'):z=z[:,::-1]
                z.astype('<f4',copy=False).tofile(target);count+=len(z)
    return count

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input',required=True,type=Path)
    p.add_argument('--sample-rate',type=float,required=True)
    p.add_argument('--format',choices=['csv-iq','ci16le','cf32le','ci16be','cf32be','ci16le-qi','cf32le-qi'],required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--hide-mcs',default='')
    args=p.parse_args()
    if Path(sys.prefix).resolve()!=PYTHON.parent.parent.resolve():
        if not PYTHON.is_file():raise RuntimeError('Install receiver dependencies as described in receiver_v1/README.md')
        os.execv(str(PYTHON),[str(PYTHON),'-m','receiver_v1.run',*sys.argv[1:]])
    from .decode import finish
    if not 1 <= args.sample_rate <= 4e9:raise ValueError('invalid sampling rate')
    hide={int(i) for i in args.hide_mcs.split(',') if i}
    out=args.out.resolve();out.mkdir(parents=True,exist_ok=True)
    import fcntl
    lock=(out/'receiver.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    inputs=dict(sha256=sha(args.input),sample_rate_hz=args.sample_rate,format=args.format,
                hidden_mcs=sorted(hide),receiver_source=hashlib.sha256(
                    b''.join((Path(__file__).resolve().parent/f).read_bytes() for f in ('run.py','front.m','decode.py'))).hexdigest())
    state=out/'receiver-input.json'
    if state.exists() and json.loads(state.read_text())!=inputs:raise ValueError('output belongs to a different run; choose a fresh output directory')
    if not state.exists() and (out/'frontend.json').exists():raise ValueError('orphaned frontend checkpoint; choose a fresh output directory')
    save(state,inputs)
    if not (out/'frontend.json').exists():
        event(out,'input','Convert original capture to a local sample work file',format=args.format)
        count=convert(args.input,args.format,out/'input.cf32')
        if count<1056:raise ValueError('capture is too short to correlate')
        event(out,'acquire','Full-file SSS correlation and independent configuration-header validation',raw_sample_count=count)
        matlab=os.environ.get('SIGNAL_MATLAB') or shutil.which('matlab') or '/home/yeah/Desktop/matlab/Matlab2024a/bin/matlab'
        env=dict(os.environ,IQ_ROOT=str(ROOT),IQ_WORK=str(out),IQ_FS=str(args.sample_rate),IQ_HIDE_MCS=','.join(map(str,sorted(hide))))
        with (out/'front.log').open('w') as log:
            with subprocess.Popen([matlab,'-batch','front'],cwd=Path(__file__).resolve().parent,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors='replace') as child:
                for line in child.stdout:
                    log.write(line);log.flush()
                    if line.startswith(('SCAN ','FRAME ')):event(out,'acquire',line.strip())
            status=child.returncode
        if status:raise RuntimeError((out/'front.log').read_text(errors='replace')[-1700:])
        (out/'input.cf32').unlink()
    meta=json.loads((out/'frontend.json').read_text())
    event(out,'header','Measured frames with accepted configuration headers',accepted=len(meta['frames']),rejected=len(meta['rejected']))
    finish(out,inputs,meta,hide)
    event(out,'complete','Receiver ledger and artifacts ready')

if __name__=='__main__':main()
