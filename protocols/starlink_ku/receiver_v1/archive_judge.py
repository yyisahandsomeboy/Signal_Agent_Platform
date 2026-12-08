"""Compare completed frequency-grid runs to the historical per-frame UT inventory."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
from .run import ROOT,save

def audit(work,reference,out):
    report=json.loads((work/'result.json').read_text())
    with (reference/'frames.csv').open() as fh:
        historical={int(r['frame']):r for r in csv.DictReader(fh)}
    records=[];problems=[]
    for rec in report['frames']:
        idx=rec['archive_frame0'];ledger=json.loads((work/rec['ledger_ref']).read_text())
        expected=historical[idx]
        keys=[(v['header_group'],v['allocation_id'],v['word_ordinal'],v['mcs']) for v in ledger['words']]
        a={(v['header_group'],v['allocation_id'],v['mcs']):v['quantity'] for v in ledger['allocations']}
        by_alloc=Counter((g,a0,m) for g,a0,j,m in keys)
        valid=len(set(keys))==len(keys) and all(by_alloc[k]==quantity for k,quantity in a.items())
        row=dict(frame=idx,accepted_headers=[rec['first_crc'],rec['second_crc']],declared=rec['words_declared'],
                 decoded=rec['words_decoded'],historically_declared=int(expected['expected']),
                 historically_verified=int(expected['verified']),identities_unique=valid)
        records.append(row)
        if not valid or row['declared']!=row['historically_declared']:problems.append(idx)
    actual={r['frame'] for r in records}
    summary=dict(input_layer=report['input_layer'],available=report['coverage']['available_frames'],processed=len(records),
                 missing_archive_frames=sorted(set(historical)-actual),duplicate_frames=len(records)-len(actual),
                 declared=report['counts']['declared'],decoded=report['counts']['decoded'],
                 failed_or_open=report['counts']['declared']-report['counts']['decoded'],
                 historically_declared=sum(r['historically_declared'] for r in records),
                 historically_verified=sum(r['historically_verified'] for r in records),frame_ledger_disagreements=problems,
                 different_decoding_totals=sum(r['decoded']!=r['historically_verified'] for r in records),
                 scope='Per-frame quantity and historical count comparison only; no reference information bits supplied',frames=records)
    save(out,summary);return summary

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    p.add_argument('--reference',type=Path,default=ROOT/'upstream/provenance/ut_ldpc_archive')
    args=p.parse_args();d=audit(args.work,args.reference,args.out);print(json.dumps({k:v for k,v in d.items() if k not in ('frames','missing_archive_frames')}))
