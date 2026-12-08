"""Negative controls for projected matrices, bit packing and research isolation."""
import tempfile,unittest
from pathlib import Path
from .algebra import equivalent,project
from . import instrument_v2 as instrument
from .measurement_v2 import write_bits
class IndependentChecks(unittest.TestCase):
    def test_row_space(self):
        a={'N':4,'rows':[[0,2],[1,3]]}
        self.assertTrue(equivalent(a,{'N':4,'rows':[[0,1,2,3],[1,3],[0,2]]})['equivalent'])
        self.assertFalse(equivalent(a,{'N':4,'rows':[[0,1],[2,3]]})['equivalent'])
    def test_puncture_eliminates_hidden_value(self):
        v=project([[0,2],[1,2]],2,3,0,1)
        self.assertEqual(v['rows'],[[0,1]])
        v=project([[0,2],[1,2]],2,3,1,0)
        self.assertTrue(equivalent(v,{'N':2,'rows':[[1],[0,1]]})['equivalent'])
    def test_coordinate_swap_and_affine_coset(self):
        from .coordinates import physical_equivalence
        ref={'N':4,'rows':[[0,2],[1]]}
        entry={'modulation':'QPSK','resources_per_unit':2}
        swapped={'N':4,'rows':[[1,3],[0]]}
        plan={'resources':2,'offset':0,'mapping':['Q','I']}
        self.assertTrue(physical_equivalence(swapped,ref,plan,entry,Path('.'))['equivalent'])
        self.assertFalse(physical_equivalence(swapped,ref,dict(plan,mapping=['-Q','I']),entry,Path('.'))['equivalent'])
    def test_family_closure(self):
        from .policy import receiver_mask
        self.assertEqual(receiver_mask({'hide_mcs':[10]}),[10,39])
        self.assertEqual(receiver_mask({'hide_mcs':[10],'groups':{'10':'migration'}}),[10])
    def test_export_order(self):
        with tempfile.TemporaryDirectory() as d:
            file=Path(d)/'info.bin';write_bits(file,0b11101,5)
            self.assertEqual(file.read_bytes(),bytes([184]))
    def test_isolated_authored_experiment(self):
        with tempfile.TemporaryDirectory() as d:
            run=Path(d);(run/'development').mkdir();(run/'judge').mkdir();(run/'judge/secret').write_text('private')
            old=instrument.RUN;instrument.RUN=run
            try:
                program='import os,socket\nfrom pathlib import Path\nassert not Path('+repr(str(run/'judge/secret'))+').exists()\nassert not os.getenv("IQ_CASE")\nassert Path("/data").is_dir()\nassert not Path("/home/yeah").exists()\ns=socket.socket();s.settimeout(.2);print("private mount absent",s.connect_ex(("1.1.1.1",80))!=0)'
                result=instrument.execute('python_experiment',{'source':program})
            finally:instrument.RUN=old
            self.assertEqual(result['exit'],0);self.assertIn('True',result['output'])
if __name__=='__main__':unittest.main()
