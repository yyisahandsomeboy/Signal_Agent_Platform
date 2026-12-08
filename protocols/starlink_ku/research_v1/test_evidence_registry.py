"""Cross-job independent holdout, historical evidence, crash/retry and simultaneous reservations."""
import concurrent.futures, hashlib, random, struct, tempfile, unittest
from pathlib import Path
from .evidence_registry import Registry, NoFreshHoldout, item
CAP=hashlib.sha256(b'test capture').hexdigest()
def pieces():
    out=[]
    for i in range(7):
        rng=random.Random(i+913)
        raw=b''.join(struct.pack('<ff',rng.choice((-1.,1.)),rng.uniform(-.1,.1)) for _ in range(180))
        out.append((dict(frame_id='T00',header_group='first',allocation_id=0,word_ordinal=i,resource_start=180*i,resource_end=180*(i+1)),raw))
    return out
class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup);self.path=Path(self.tmp.name)/'e.sqlite3'
        self.r=Registry(self.path);self.addCleanup(self.r.close)
    def test_same_run_retry_and_wait(self):
        obs=pieces()[:4];used,scope=self.r.reserve('first',CAP,5,iter(obs))
        self.assertEqual((used,scope),(obs,'fresh_reserved'))
        vals,retry=self.r.reserve('first',CAP,5,iter(obs))
        self.assertEqual((vals,retry),(obs,'replay'))
        self.r.opened('first')
        with self.assertRaises(NoFreshHoldout):self.r.reserve('new',CAP,5,iter(obs))
        self.assertEqual(self.r.db.execute("SELECT count(*) FROM claims WHERE case_id='new'").fetchone()[0],0)
    def test_concurrent_and_scored(self):
        obs=pieces()
        def reserve(key):
            r=Registry(self.path)
            try:return r.reserve(key,CAP,5,iter(obs))[0]
            finally:r.close()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            a,b=pool.map(reserve,['a','b'])
        self.assertNotEqual(a[3],b[3]);self.assertNotIn(a[3],b[:3]);self.assertNotIn(b[3],a[:3])
        self.assertFalse(self.r.score('b',CAP,5,*a[3]))
        self.r.opened('a')
        self.assertTrue(self.r.score('b',CAP,5,*a[3]))
        untouched=next(o for o in obs if o not in a and o not in b)
        self.assertTrue(self.r.score('external',CAP,5,*untouched))
        with self.assertRaises(NoFreshHoldout):self.r.reserve('c',CAP,5,iter([*a[:3],untouched]))
    def test_alias_and_overlap(self):
        obs=pieces();self.r.reserve('a',CAP,5,iter(obs[:4]))
        w,raw=obs[3];alias=dict(w,frame_id='alternate',word_ordinal=10,resource_start=9000,resource_end=9180)
        # Tiny perturbed soft observation, new name and interval, same hard symbols.
        perturbed=b''.join(struct.pack('<ff',x*1.01,y) for x,y in struct.iter_unpack('<ff',raw))
        with self.assertRaises(NoFreshHoldout):self.r.reserve('b',CAP,5,iter([*obs[:3],(alias,perturbed)]))
        overlap=dict(w,word_ordinal=12,resource_start=w['resource_start']+30,resource_end=w['resource_end']+30)
        self.assertFalse(self.r.score('other',CAP,5,overlap,obs[5][1]))
    def test_import_does_not_rewrite_or_promote(self):
        obs=pieces()
        for i,(w,raw) in enumerate(obs[:4]):
            self.r.insert('legacy',str(i),item(CAP,5,w,raw),'holdout' if i==3 else 'development',True,'historical')
        self.assertEqual(self.r.describe('legacy')['fresh_count'],0)
        selected,_=self.r.reserve('new',CAP,5,iter(obs[:5]))
        self.assertEqual(selected[3],obs[4])
        self.assertEqual(self.r.describe('new')['fresh_count'],0);self.r.opened('new')
        self.assertEqual(self.r.describe('new')['fresh_count'],1)
