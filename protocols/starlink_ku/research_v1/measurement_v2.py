"""Score only explicitly chosen symbol mapping, resource boundaries and H."""
import array, hashlib, json, math, random, struct, subprocess
from itertools import accumulate
from pathlib import Path
from .algebra import packed, pivots
HERE=Path(__file__).resolve().parent
LABELS={'I','Q','innerI','innerQ'}
def load(path):
    return json.loads(Path(path).read_text())
def digest(data):
    return hashlib.sha256(data).hexdigest()
def dump(path, data):
    path=Path(path)
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False))
    tmp.replace(path)
def write_bits(path,word,width):
    table=bytes(int(f'{n:08b}'[::-1],2) for n in range(256))
    path.write_bytes((word%(1<<width)).to_bytes((width+7)//8,'little').translate(table))
def read_iq(raw):
    if not raw or len(raw)%8:
        raise ValueError('complex64 observation length')
    xy=list(struct.iter_unpack('<ff',raw))
    if any(not math.isfinite(x) or not math.isfinite(y) for x,y in xy):
        raise ValueError('nonfinite observation')
    return xy
def metrics(raw, model, proposal, details=False):
    n,k=model['N'],model['K']
    xy=read_iq(raw)
    start,q=proposal['offset'],proposal['resources']
    if not (0<=start and q>=1 and start+q<=len(xy)):
        raise ValueError('resource hypothesis beyond observation')
    labels=proposal['mapping']
    points=proposal.get('points')
    if points:
        if not isinstance(points,list) or len(points) not in (2,4,8,16,32,64) or len(points)!=(1<<len(labels)) or any(len(p)!=2 or not all(isinstance(v,(int,float)) and math.isfinite(v) and abs(v)<=8 for v in p) for p in points):
            raise ValueError('invalid explicit constellation, indexed by LSB-first symbol labels')
    elif not labels or any(x.lstrip('-') not in LABELS for x in labels) or len(set(x.lstrip('-') for x in labels))!=len(labels):
        raise ValueError('unsupported or repeated symbol label')
    if not n<=q*len(labels)<n+len(labels):
        raise ValueError('resource count and mapped bit count disagree with N')
    xy=xy[start:start+q]
    scale=math.sqrt(sum(x*x+y*y for x,y in xy)/q)
    if scale<1e-12: raise ValueError('zero energy')
    llr=[]
    for x,y in xy:
        a,b=x/scale,y/scale
        if points:
            distances=[(a-px)**2+(b-py)**2 for px,py in points]
            for j in range(len(labels)):
                zero=min(d for idx,d in enumerate(distances) if not (idx>>j)&1)
                one=min(d for idx,d in enumerate(distances) if (idx>>j)&1)
                llr.append(8*(one-zero))
            continue
        values={'I':a,'Q':b,'innerI':abs(a)-2/math.sqrt(10),'innerQ':abs(b)-2/math.sqrt(10)}
        for tag in labels:
            llr.append(8*values[tag.lstrip('-')]*(-1 if tag.startswith('-') else 1))
    llr=llr[:n]
    hard=[int(v<0) for v in llr]
    rows=model['rows']
    def syndrome(word):
        return sum(sum(word[j] for j in row)%2 for row in rows)
    initial=syndrome(hard)
    control=syndrome(hard[1:]+hard[:1])
    report={'N':n,'K':k,'raw_unsatisfied':initial,'checks':len(rows),'shift1_control':control}
    if proposal.get('control')=='seeded_shuffle_v2':
        shuffled=hard.copy()
        random.Random(684291).shuffle(shuffled)
        control=syndrome(shuffled)
        report['shuffle_control']=control
    if not details: return report
    result=hard
    iterations=0
    if initial:
        deg=max(map(len,rows))
        if deg>32 or min(map(len,rows))<2: raise ValueError('decoder degree outside native support')
        cols=[c for r in rows for c in r]
        offsets=[0,*accumulate(map(len,rows))]
        payload=struct.pack('<7i',1,1,n,k,n,len(rows),len(cols))+array.array('i',offsets+cols).tobytes()
        payload+=struct.pack('<8i4f',2,1,0,60,0,1,1,0,1.,.85,.6,.8)+array.array('f',llr).tobytes()
        proc=subprocess.run([str(HERE/'ldpc_decoder')],input=payload,capture_output=True,timeout=12)
        if proc.returncode or len(proc.stdout)<8: raise ValueError('native decoder rejected graph')
        remaining,iterations=struct.unpack_from('<ii',proc.stdout)
        if remaining:
            return dict(report,decoded=False,post_unsatisfied=remaining,iterations=iterations),None
        result=list(proc.stdout[8:])
        if len(result)!=n: raise ValueError('short decoder response')
    # Independently solve parity from information bits, not H*c alone.
    word=sum(bit<<i for i,bit in enumerate(result))
    low=(1<<k)-1
    equations=[(r>>k)<<1|((r&word&low).bit_count()%2) for r in packed(rows)]
    p=pivots(equations)
    if 0 in p or len(p)!=n-k: raise ValueError('parity reconstruction not unique')
    parity=0
    for key in sorted(p):
        equation=p[key]
        bit=((equation>>1 & parity).bit_count() ^ equation)&1
        parity|=bit<<(key-1)
    change=sum(abs(llr[i]) for i in range(n) if hard[i]!=result[i])/max(1e-9,sum(map(abs,llr)))
    post=syndrome(result)
    valid=post==0 and parity==word>>k and change<=0.12 and control>max(1,len(rows)*.15)
    report.update(decoded=bool(valid),post_unsatisfied=post,iterations=iterations,
                  reencode_agrees=parity==word>>k,changed_weight_fraction=change)
    return report,word
