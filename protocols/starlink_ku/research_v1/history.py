"""Backfill operator-only historical identities without editing old outcomes or model inputs."""
import base64,hashlib,json,os,sqlite3
from contextlib import closing
from pathlib import Path
from .evidence_registry import ROOT, RUNTIME, Registry,item,valid_hash,slot_id

def read(p):return json.loads(p.read_text())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def cap_for(case):
    meta=read(case/'development/case.json')
    if valid_hash(meta.get('capture_sha256')):return meta['capture_sha256']
    opus=case.parent.parent/'manifest.json'
    if opus.exists():
        cap=read(opus).get('input_sha256')
        if valid_hash(cap):return cap
    # Explicit provenance of the two externally launched West Xidian acceptance runs.
    if case.parent.parent==Path(__file__).resolve().parent/'evaluations' and case.parent.name in ('xidian-n02','xidian-t02'):
        return read(ROOT/'runtime/judge_v1/word-reference.json')['capture_sha256']
    if meta.get('capture')=='UT exemplar250-257':
        return next(v['source']['raw_capture_sha256'] for v in read(ROOT/'viewer/manifest.json')['frames'] if v['sha256']==meta['source_sha256'])
    raise ValueError('historical case lacks authoritative capture hash: '+str(case))
def changed(reg,path,version,fn):
    row=reg.db.execute('SELECT hash FROM imports WHERE source=?',(str(path),)).fetchone()
    if row and row[0]==version:return
    def apply():
        fn();reg.db.execute('INSERT OR REPLACE INTO imports VALUES (?,?)',(str(path),version))
    reg.transaction(apply)
def import_baseline_claims(reg, source):
    """Import identity records only, preserving sealed roles and existing reservations."""
    source = Path(source).resolve()
    if source == reg.path.resolve():
        return
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as legacy:
        legacy.row_factory = sqlite3.Row
        records = list(legacy.execute("SELECT * FROM claims"))
    def commit():
        for row in records:
            reg.insert(row["case_id"], row["slot"], row, row["role"], row["opened"], "historical")
    reg.transaction(commit)


def sync(reg):
    # The standard baseline installer links the reference file from the old judge directory.
    # An explicit database path can be set on hosts with copied reference fixtures.
    configured = os.environ.get("STARLINK_BASELINE_EVIDENCE")
    reference = ROOT / "runtime/judge_v1/word-reference.json"
    if configured:
        import_baseline_claims(reg, Path(configured))
    elif reference.is_symlink():
        legacy = reference.resolve().with_name("research-evidence.sqlite3")
        if not legacy.is_file():
            raise ValueError("linked judge has no evidence registry; cannot certify a new holdout")
        import_baseline_claims(reg, legacy)
    ledgers = []
    for run_root in (ROOT / "runtime/iq", RUNTIME / "runs"):
        ledgers.extend(run_root.glob("*/research/mcs-*/judge/ledger.json"))
    ledgers+=list((Path(__file__).resolve().parent/'evaluations').glob('*/mcs-*/judge/ledger.json'))
    ledgers+=list((Path(__file__).resolve().parent/'evaluations').glob('*/judge/ledger.json'))
    for ledger in sorted(ledgers):
        case=ledger.parent.parent;record=read(ledger);cap=cap_for(case);mcs=record['target']
        opened=(case/'grade.json').is_file() or (not record.get('evidence_registry') and (case/'freeze.json').is_file())
        def index_case():
            for i,(loc,h) in enumerate(zip(record['ids'],record['soft_sha256'])):
                source=case/('judge/holdout.cf32' if i==3 else 'development/'+str(i)+'.cf32')
                claim=item(cap,mcs,loc,source.read_bytes(),h)
                reg.insert(str(case.resolve()),str(i),claim,'holdout' if i==3 else 'development',i==3 and opened,'historical')
        changed(reg,ledger,sha(ledger)+str(opened),index_case)
        file=case.parent/'report.json'
        if not file.is_file():continue
        version=sha(file)+':'+str(mcs)
        def index_report():
            for w in read(file).get('words',[]):
                if w.get('mcs')!=mcs or w.get('evidence_role') not in ('postfreeze_reuse','selection','diagnostic_selection'):continue
                if w.get('resource_end') is None:continue
                if w.get('evidence_role')=='postfreeze_reuse' and not w.get('measurement') and w.get('decode_status') not in ('decoded','candidate_only'):continue
                claim=item(cap,mcs,w)
                reg.insert(str(case.resolve()),'score-'+slot_id(w),claim,'scored',True,'historical')
        # A shared report may cover several MCS. Each target gets its own import cursor.
        changed(reg,str(file)+'#'+str(mcs),version,index_report)
    old=ROOT/'runtime/blind/data';manifest=old/'provenance.json'
    if not manifest.is_file():return
    def index_legacy():
        pages=read(ROOT/'viewer/manifest.json')['frames']
        captures={p['sha256']:p['source']['raw_capture_sha256'] for p in pages}
        arrays={s:iter(read(old/(s+'.json'))) for s in ('train','validation','holdout')}
        for j,w in enumerate(read(manifest)):
            raw=base64.b64decode(next(arrays[w['split']]),validate=True)
            loc=dict(frame_id=w['frame'],header_group='first_body',allocation_id=1,word_ordinal=w['word'],
                     resource_start=None,resource_end=None)
            rec=item(captures[w['page_sha']],5,loc,raw,w['sha256'])
            reg.insert('archived-blind-ut-35',str(j),rec,'holdout' if w['split']=='holdout' else 'development',True,'historical')
    changed(reg,manifest,sha(manifest),index_legacy)
if __name__=='__main__':
    reg=Registry()
    try:
        sync(reg)
        print([tuple(x) for x in reg.db.execute('SELECT origin,role,count(*) FROM claims GROUP BY origin,role')])
    finally:reg.close()
