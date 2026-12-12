"""Trusted cross-run evidence registry. Only the operator and the judge open this database."""
import hashlib,json,os,sqlite3,struct,time
from pathlib import Path

ROOT=Path(__import__("os").environ.get("SIGNAL_PLATFORM_ROOT", str(Path(__file__).resolve().parents[3])))
RUNTIME = Path(os.environ.get('SIGNAL_PLATFORM_RUNTIME', str(ROOT / 'runtime'))).resolve()
DEFAULT = RUNTIME / 'judge_v1/research-evidence.sqlite3'
class NoFreshHoldout(ValueError):pass
def canonical(x):return json.dumps(x,sort_keys=True,separators=(',',':'),ensure_ascii=False)
def valid_hash(h):return isinstance(h,str) and len(h)==64 and all(c in '0123456789abcdef' for c in h)
def slot_id(w):return canonical([w.get(k) for k in ('frame_id','header_group','allocation_id','word_ordinal')])
def item(capture,mcs,w,raw=None,raw_sha=None):
    if not valid_hash(capture):raise ValueError('capture SHA-256 missing; fresh evidence cannot be certified')
    start,end=w.get('resource_start'),w.get('resource_end')
    if raw is None and not raw_sha and (start is None or end is None):raise ValueError('missing sample identity')
    n=axis=0;hard=b''
    if raw is not None:
        if not raw or len(raw)%8:raise ValueError('invalid real soft envelope')
        h=hashlib.sha256(raw).hexdigest()
        if raw_sha and raw_sha!=h:raise ValueError('historical raw fingerprint mismatch')
        raw_sha=h;n=len(raw)//8
        xs=list(struct.iter_unpack('<ff',raw))
        a=sum(x*x for x,y in xs);b=sum(y*y for x,y in xs)
        axis=1 if a>6*b else 2 if b>6*a else 3
        hard=bytearray((n*2+7)//8)
        for i,(x,y) in enumerate(xs):
            bits=(int(x<0) if axis&1 else 0)|(2*int(y<0) if axis&2 else 0)
            hard[i//4]|=bits<<((i%4)*2)
        hard=bytes(hard)
    return dict(capture=capture,mcs=int(mcs),frame=str(w.get('frame_id')),start=start,end=end,source=slot_id(w),
                sha=raw_sha or '',n=n,axis=axis,hard=hard)
def same(a,b):
    if a['capture']==b['capture'] and a['frame']==b['frame']:
        if a['source']==b['source']:return True
        if None not in (a['start'],a['end'],b['start'],b['end']) and max(a['start'],b['start'])<min(a['end'],b['end']):return True
    if a['sha'] and a['sha']==b['sha']:return True
    if not a['n'] or a['n']!=b['n'] or a['axis']!=b['axis']:return False
    return (int.from_bytes(a['hard'],'little')^int.from_bytes(b['hard'],'little')).bit_count()<=max(2,a['n']//32)
class Registry:
    def __init__(self,path=DEFAULT):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(str(path),timeout=90,isolation_level=None)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA busy_timeout=90000')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS claims(case_id TEXT,slot TEXT,capture TEXT,mcs INTEGER,frame TEXT,start INTEGER,end INTEGER,source TEXT,sha TEXT,n INTEGER,axis INTEGER,hard BLOB,role TEXT,opened INTEGER,origin TEXT,created REAL,PRIMARY KEY(case_id,slot))')
        self.db.execute('CREATE INDEX IF NOT EXISTS ix_mcs ON claims(mcs)')
        self.db.execute('CREATE TABLE IF NOT EXISTS imports(source TEXT PRIMARY KEY,hash TEXT)')
        self.path.chmod(0o600)
    def close(self):self.db.close()
    def insert(self,key,slot,r,role,opened,origin):
        prior=self.db.execute('SELECT capture,mcs,source,sha FROM claims WHERE case_id=? AND slot=?',(key,slot)).fetchone()
        if prior:
            if (prior['capture'],prior['mcs'],prior['source'])!=(r['capture'],r['mcs'],r['source']):
                raise ValueError('evidence ledger identity changed for an existing case slot')
            if r['sha'] and prior['sha'] and r['sha']!=prior['sha']:
                raise ValueError('existing case evidence bytes changed')
        self.db.execute('INSERT INTO claims VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(case_id,slot) DO UPDATE SET opened=max(claims.opened,excluded.opened),sha=CASE WHEN claims.sha=\'\' THEN excluded.sha ELSE claims.sha END,n=max(claims.n,excluded.n),axis=max(claims.axis,excluded.axis),hard=CASE WHEN length(claims.hard)=0 THEN excluded.hard ELSE claims.hard END',(key,slot,*[r[c] for c in ('capture','mcs','frame','start','end','source','sha','n','axis','hard')],role,int(opened),origin,time.time()))
    def transaction(self,op):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            result=op();self.db.execute('COMMIT');return result
        except BaseException:
            self.db.execute('ROLLBACK');raise
    def reserve(self,key,capture,mcs,pieces):
        def operation():
            former=list(self.db.execute('SELECT * FROM claims WHERE case_id=? AND slot IN ("0","1","2","3") ORDER BY slot',(key,)))
            if former and (len(former)!=4 or any(x['capture']!=capture or x['mcs']!=mcs for x in former)):raise ValueError('existing split belongs to different capture or MCS')
            records=list(self.db.execute('SELECT * FROM claims WHERE mcs=?',(mcs,)))
            families={};replay={}
            for ident,raw in pieces:
                if not raw or len(raw)%8:continue
                r=item(capture,mcs,ident,raw)
                if former:
                    for old in former:
                        if old['source']==r['source'] and old['sha']==r['sha']:
                            replay[old['slot']]=(ident,raw)
                    if len(replay)==4:return [replay[str(i)] for i in range(4)],'replay'
                    continue
                overlaps=[x for x in records if same(x,r)]
                if any(x['role']=='holdout' and not x['opened'] for x in overlaps):continue
                # Previously exposed units may be development only; pending holdouts remain private.
                pool=families.setdefault(r['n'],[])
                if any(same(c[2],r) for c in pool):continue
                exposed=bool(overlaps)
                if exposed and sum(c[3] for c in pool)>=3:continue
                pool.append((ident,raw,r,exposed))
                fresh=[c for c in pool if not c[3]]
                if len(pool)<4 or not fresh:continue
                held=fresh[-1]
                dev=sorted((c for c in pool if c is not held),key=lambda c:not c[3])[:3]
                assigned=[*dev,held]
                for i,(_,_,claim,_) in enumerate(assigned):
                    self.insert(key,str(i),claim,'holdout' if i==3 else 'development',False,'new')
                return [(w,raw) for w,raw,_,_ in assigned],'fresh_reserved'
            if former:raise ValueError('prior split input changed; same-case replay denied')
            raise NoFreshHoldout('no fresh independent holdout with three distinct development units; wait for new observations or replay the existing case')
        return self.transaction(operation)
    def score(self,key,capture,mcs,w,raw):
        claim=item(capture,mcs,w,raw)
        def op():
            pending=self.db.execute("SELECT * FROM claims WHERE mcs=? AND case_id!=? AND role='holdout' AND opened=0",(mcs,key))
            if any(same(c,claim) for c in pending):return False
            self.insert(key,'score-'+slot_id(w),claim,'scored',True,'new')
            return True
        return self.transaction(op)
    def opened(self,key):
        self.db.execute("UPDATE claims SET opened=1 WHERE case_id=? AND role='holdout'",(key,))
    def verification_tier(self, mcs: int) -> str:
        rows = list(self.db.execute("SELECT DISTINCT capture, frame FROM claims WHERE mcs=? AND opened=1", (int(mcs),)))
        caps = {r["capture"] for r in rows if r["capture"]}
        frames = {(r["capture"], r["frame"]) for r in rows if r["frame"]}
        return classify_verification_tier(len(caps), len(frames))

    def describe(self,key):
        rows=list(self.db.execute("SELECT origin,opened,role,sha,mcs FROM claims WHERE case_id=? AND slot='3'",(key,)))
        if not rows:return {'status':'historical_unindexed','fresh_count':0,'verification_tier':'tier_1_intra_frame_holdout'}
        row=rows[0];tier=self.verification_tier(row['mcs'])
        return {'status':'fresh_reserved' if row['origin']=='new' else 'historical_replay',
                'fresh_count':int(row['origin']=='new' and row['opened']), 'holdout_opened':bool(row['opened']),'holdout_sha256':row['sha'],
                'verification_tier':tier}


VERIFICATION_TIERS = (
    "tier_1_intra_frame_holdout",
    "tier_2_multi_frame_same_capture",
    "tier_3_cross_capture_verified",
)


def classify_verification_tier(distinct_captures: int, distinct_frames: int) -> str:
    if distinct_captures >= 2:
        return "tier_3_cross_capture_verified"
    if distinct_frames >= 2:
        return "tier_2_multi_frame_same_capture"
    return "tier_1_intra_frame_holdout"
