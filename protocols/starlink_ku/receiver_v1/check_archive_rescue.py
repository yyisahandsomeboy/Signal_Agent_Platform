"""Validate second-pass exports against the first-pass ledger and registered checks."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import os
import sys

from .run import PYTHON, ROOT, save, sha


def verify(rx,out):
    import numpy as np
    work=rx.resolve();folder=out.resolve()
    result=json.loads((folder/'report.json').read_text())
    if result['source_sha256']!=sha(work/'result.json'):raise ValueError('source baseline changed')
    bank=ROOT/'upstream/matlab/protocol_receiver/models'
    catalog=json.loads((bank/'ar4ja_observed_mcs.json').read_text())
    models={x['mcs']:x for x in catalog['formats']}
    matrices=json.loads((bank/catalog['matrices_path']).read_text())
    graphs={}
    by_frame=defaultdict(list)
    for w in result['words']:by_frame[w['frame_id']].append(w)
    by_mcs=Counter();total_bits=0
    def key(w):return w['header_group'],w['allocation_id'],w['word_ordinal'],w['mcs']
    for fid,words in by_frame.items():
        src=json.loads((work/'frames'/fid/'result.json').read_text())
        original={key(w):w for w in src['words']}
        if len({key(w) for w in words})!=len(words):raise ValueError('duplicate word')
        for w in words:
            conf=models[w['mcs']]
            if conf['H_sha256']!=w['matrix_ref']:raise ValueError('wrong registered model')
            if w['mcs'] not in graphs:
                groups=defaultdict(list)
                for cols in matrices[conf['H_sha256']]['H_support_0based']:groups[len(cols)].append(cols)
                graphs[w['mcs']]=[np.asarray(rows,dtype=np.int32) for rows in groups.values()]
            old=original[key(w)]
            if old['decode_status']!='failed' or (w['resource_start'],w['resource_end'])!=(old['resource_start'],old['resource_end']):raise ValueError('unexpected rescue identity or boundary')
            def read_bits(k,ref):
                p=(folder/w[ref]).resolve()
                if not p.is_relative_to(folder) or p.stat().st_size!=(k+7)//8:raise ValueError('wrong exported file')
                return np.unpackbits(np.fromfile(p,dtype='u1'),bitorder='big')[:k]
            code=read_bits(conf['N'],'codeword_ref');info=read_bits(conf['K'],'info_ref')
            if not np.array_equal(code[:conf['K']],info):raise ValueError('wrong information bit coordinate')
            if any(np.bitwise_xor.reduce(code[group],axis=1).any() for group in graphs[w['mcs']]):raise ValueError('nonzero check syndrome')
            if w['observed_parity_hard_agreement']<.88 or w['mean_signed_llr']<=0:raise ValueError('insufficient soft agreement')
            by_mcs[w['mcs']]+=1;total_bits+=len(code)
    if sum(by_mcs.values())!=result['counts']['recovered']:raise ValueError('total mismatch')
    summary=dict(verified_second_pass_words=sum(by_mcs.values()),full_bits_checked=total_bits,
                 by_mcs=by_mcs,reference_scope='effective H, complete systematic prefix, first-pass identity and recorded observation controls',
                 first_pass_result_sha256=result['source_sha256'],second_pass_report_sha256=sha(folder/'report.json'))
    save(folder/'verification.json',summary)
    return summary


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--receiver-dir',required=True,type=Path);p.add_argument('--out',required=True,type=Path)
    args=p.parse_args()
    if Path(sys.prefix).resolve()!=PYTHON.parent.parent.resolve():
        os.execv(str(PYTHON),[str(PYTHON),'-m','receiver_v1.check_archive_rescue',*sys.argv[1:]])
    print(json.dumps(verify(args.receiver_dir,args.out)))
