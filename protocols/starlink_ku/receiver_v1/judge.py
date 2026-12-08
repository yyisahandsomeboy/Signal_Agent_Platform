"""Independent Xidian golden manifest from archived descrambled allocation bytes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import numpy as np

ROOT=Path(__import__("os").environ.get("SIGNAL_PLATFORM_ROOT", str(Path(__file__).resolve().parents[3])))
def save(path,data):
    temp=path.with_suffix('.part');temp.write_text(json.dumps(data,indent=2,ensure_ascii=False)+'\n');temp.replace(path)

def digest(b):return hashlib.sha256(b).hexdigest()

def identity(word):return (word['frame_id'],word['header_group'],word['allocation_id'],word['word_ordinal'],word['mcs'])

def mask(k):
    seq=[(0x01fb>>i)&1 for i in range(14,-1,-1)]
    for i in range(15,k):seq.append(seq[i-14]^seq[i-15])
    return np.asarray(seq,dtype=np.uint8).reshape(-1,8)[:,::-1].ravel()

def prepare(judge):
    phy=json.loads((judge/'phy_summary.json').read_text())
    report=json.loads((judge/'mac_and_fec.json').read_text())
    accepted={f['frame']:f for f in report['frames']}
    truth=[];used=set();starts={}
    with np.load(judge/'decoded_allocations.npz',allow_pickle=False) as old:
        for f in phy:
            fid=f['id'];starts[fid]=f['start_sample0']
            for group in ('first','second'):
                ent=f[group]['fields']['entries'];ent=ent if isinstance(ent,list) else [ent]
                for ai,e in enumerate(ent):
                    m,n=e['index8'],e['quantity'];name=f'{fid}_{group}_{m}'
                    if group=='first':
                        passed=f['code5_passed'];k=1024
                    else:
                        target=accepted[fid]['second_allocations'][ai];assert (m,n)==(target['mcs'],target['units'])
                        passed=target['passed'];k=target.get('k')
                    assert passed in (n,0), 'allocation-level golden cannot represent partially labeled words'
                    original=None
                    if passed:
                        assert name not in used and name in old.files
                        used.add(name)
                        raw=old[name].astype(np.uint8,copy=False)
                        assert k and raw.size*8==n*k
                        decoded=np.unpackbits(raw,bitorder='little').reshape(n,k)^mask(k)
                        assert np.array_equal(np.packbits(decoded^mask(k),axis=1,bitorder='little').ravel(),raw)
                        original=decoded
                    for j in range(n):
                        w=dict(frame_id=fid,header_group=group,allocation_id=ai,word_ordinal=j,mcs=m,k=k,
                               reference_status='available' if original is not None else 'historically_unresolved')
                        if original is not None:
                            w['expected_hex']=np.packbits(original[j],bitorder='big').tobytes().hex()
                        truth.append(w)
        assert set(old.files)==used
    assert len(truth)==627 and len({identity(w) for w in truth})==627 and sum('expected_hex' in w for w in truth)==620 and len(starts)==18
    manifest=dict(capture_sha256='797e13e5788f1a54269cc77a8232e259b61933e4bef4d89cd08854c80649f115',source_sha256={f:digest((judge/f).read_bytes()) for f in ('phy_summary.json','mac_and_fec.json','decoded_allocations.npz')},
                  coordinate='LDPC systematics before descrambling; pack MSB first',start_samples=starts,words=truth,
                  preparation='Undo within-byte LSB packing and XOR per-word PN; every allocation checked by exact forward transform')
    save(judge/'word-reference.json',manifest)

def score(judge,work,output=None,merged_result=None):
    ref=json.loads((judge/'word-reference.json').read_text())
    result=merged_result if merged_result is not None else json.loads((work/'result.json').read_text())
    rows={identity(w):w for w in result['words']};expected={identity(w) for w in ref['words']}
    model_dir=ROOT/'upstream/matlab/protocol_receiver/models'
    catalog=json.loads((model_dir/'ar4ja_observed_mcs.json').read_text())
    formats={r['mcs']:r for r in catalog['formats']}
    matrices=json.loads((model_dir/catalog['matrices_path']).read_text())
    grouped={}
    def exported_word_ok(mcs,full,info,n,k):
        m=formats.get(mcs)
        if not m or n!=m['N'] or k!=m['K'] or full.stat().st_size!=(n+7)//8:return False
        cols=m['H_sha256']
        if cols not in grouped:
            by={}
            for row in matrices[cols]['H_support_0based']:by.setdefault(len(row),[]).append(row)
            grouped[cols]=[np.asarray(value,dtype=np.int32) for value in by.values()]
        bits=np.unpackbits(np.fromfile(full,dtype=np.uint8),bitorder='big')[:n]
        actual_info=np.unpackbits(np.frombuffer(info,dtype=np.uint8),bitorder='big')[:k]
        return bool(np.array_equal(bits[:k],actual_info) and not any(np.bitwise_xor.reduce(bits[g],axis=1).any() for g in grouped[cols]))
    diffs=[];matched=errors=badlen=badwords=0;extras=[];unresolved=[]
    for oracle in ref['words']:
        key=identity(oracle);actual=rows.get(key)
        difference=None;valid=False;ok=False;full_ok=None
        if 'expected_hex' in oracle:
            if actual and actual['decode_status']=='decoded' and actual['info_ref'] and actual['codeword_ref']:
                path=(work/actual['info_ref']).resolve();full=(work/actual['codeword_ref']).resolve()
                if not (path.is_relative_to(work.resolve()) and full.is_relative_to(work.resolve())):
                    raise ValueError('Receiver export path is outside the run')
                info=path.read_bytes();refbits=bytes.fromhex(oracle['expected_hex'])
                valid=actual['info_bit_length']==oracle['k'] and len(info)==len(refbits) and full.stat().st_size==(actual['codeword_bit_length']+7)//8
                if valid:
                    difference=sum((a^b).bit_count() for a,b in zip(info,refbits))
                    full_ok=exported_word_ok(oracle['mcs'],full,info,actual['codeword_bit_length'],oracle['k'])
                    badwords+=not full_ok
                    errors+=difference;ok=difference==0 and full_ok;matched+=ok
                else:badlen+=1
            if not ok:diffs.append(dict(key=key,differing_bits=difference,lengths_valid=valid,full_word_matches_information_and_matrix=full_ok))
        elif actual and actual['decode_status']=='decoded':extras.append(key)
        else:unresolved.append(key)
    frame_rows={f['frame_id']:f for f in result['frames']}
    residuals={fid:frame_rows[fid]['raw_start']-start for fid,start in ref['start_samples'].items() if fid in frame_rows}
    aligned=len(residuals)==18 and all(abs(x)<=64 for x in residuals.values())
    missing=sorted(expected-rows.keys());extraneous=sorted(rows.keys()-expected);dups=len(result['words'])-len(rows)
    capture_match=result['input']['sha256']==ref['capture_sha256'] and result['input']['sample_rate_hz']==480e6
    passed=capture_match and aligned and len(frame_rows)==18 and len(result['frames'])==18 and matched==620 and not diffs and not (missing or extraneous or dups)
    summary=dict(passed=passed,capture_match=capture_match,accepted_frames=len(frame_rows),reference_frames=18,declared=len(rows),bit_exact=matched,reference_count=620,
                 differing_bits=errors,length_mismatches=badlen,full_word_mismatches=badwords,missing=missing,extra=extraneous,duplicate_count=dups,
                 failed_comparisons=diffs,new_candidates=extras,historically_unresolved_still_open=unresolved,
                 start_sample_residuals=residuals,approved_start_tolerance_input_samples=64,
                 reference_manifest_sha256=digest((judge/'word-reference.json').read_bytes()),run_input=result['input'])
    save(output or judge/(work.name+'-score.json'),summary)
    return summary

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('command',choices=['prepare','score']);p.add_argument('--judge',type=Path,default=ROOT/'runtime/judge_v1');p.add_argument('--work','--result',dest='work',type=Path);p.add_argument('--out',type=Path)
    args=p.parse_args()
    if args.command=='prepare':prepare(args.judge);print('reference prepared')
    else:
        if not args.work:p.error('score needs --work')
        s=score(args.judge,args.work,args.out);print(json.dumps({k:s[k] for k in ['passed','declared','bit_exact','reference_count','differing_bits']}));sys.exit(0 if s['passed'] else 1)
