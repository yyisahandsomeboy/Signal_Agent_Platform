"""Exercise binary/CSV input conversion and reject an altered parity-bit export."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile

import numpy as np
from .judge import score
from .run import ROOT,convert

def check(known):
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        data=folder/'unheaded.csv';data.write_text('1.25,-0.5\n2,3\n')
        dest=folder/'checked.cf32'
        assert convert(data,'csv-iq',dest)==2
        assert np.array_equal(np.fromfile(dest,dtype='<f4').reshape(2,2),[[1.25,-.5],[2,3]])
        broken=folder/'short.ci16';broken.write_bytes(b'\0\0\0')
        try:convert(broken,'ci16le',dest)
        except ValueError:pass
        else:raise AssertionError('partial complex sample accepted')
        src=json.loads((known/'result.json').read_text())
        work=folder/'receiver';work.mkdir()
        shutil.copy2(known/'result.json',work/'result.json');shutil.copytree(known/'bits',work/'bits')
        w=src['words'][0];target=work/w['codeword_ref']
        bit=w['info_bit_length'];content=bytearray(target.read_bytes());content[bit//8]^=1<<(7-bit%8);target.write_bytes(content)
        verdict=score(ROOT/'runtime/judge_v1',work,folder/'score.json')
        assert not verdict['passed'] and verdict['full_word_mismatches']==1 and verdict['differing_bits']==0
    print('numeric two-column CSV, truncated IQ, and corrupted full-word controls passed')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--work',required=True,type=Path);check(p.parse_args().work)
