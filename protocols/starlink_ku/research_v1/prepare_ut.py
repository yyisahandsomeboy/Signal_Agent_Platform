"""Prepare independent UT frequency-grid demonstrations; retain original resource provenance."""
import argparse,base64,json,re
from pathlib import Path
from .casework_v2 import ROOT,prepare
from .measurement import digest,load
def main():
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=['migration','construction']);p.add_argument('run',type=Path)
    a=p.parse_args();fr=2 if a.mode=='migration' else 1;target=66 if a.mode=='migration' else 5
    viewer=ROOT/'viewer';item=load(viewer/'manifest.json')['frames'][fr-1]
    raw=(viewer/item['page']).read_bytes()
    if digest(raw)!=item['sha256']:raise ValueError('source page digest mismatch')
    d=json.loads(re.search(rb'id="frameData" type="application/json">(.*?)</script>',raw,re.S)[1])
    region=next(r for r in d['regions'] if r['id']==target)
    base=region['start_r0'];end=region['end_exclusive_r0'];qty=region['quantity']
    q,rem=divmod(end-base,qty)
    if rem:raise ValueError('indivisible allocation envelope')
    grid=base64.b64decode(d['after_b64']);rows=d['payload_rows0']
    def units():
        for i in range(qty):
            start=base+i*q
            raw=b''.join(grid[k:k+8] for r in range(start,start+q) for k in [(1024*(1+r//1004)+rows[r%1004])*8])
            yield dict(frame_id=fr,header_group=region['kind'],allocation_id=d['regions'].index(region),word_ordinal=i+1,mcs=target,resource_start=start,resource_end=start+q),raw
    meta=dict(capture_sha256=item['source']['raw_capture_sha256'],capture='UT exemplar250-257',input_layer='archived phase-corrected frequency grid',
              frame=fr,allocation_resources=end-base,announced_quantity=qty,source_sha256=item['sha256'],
              resource_unit_basis='endpoints of archived allocation divided by quantity; conditional PHY backend test, not live boundary discovery')
    prepare(a.run,units(),meta,target,a.mode)
if __name__=='__main__':main()
