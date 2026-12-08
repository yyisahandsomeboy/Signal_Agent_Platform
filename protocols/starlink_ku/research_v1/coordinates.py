"""Independent change of coordinates between frozen candidate labels and real symbol labels."""
import math
from pathlib import Path
from .measurement_v2 import load
from .algebra import equivalent
def official_symbols(name,model_dir):
    if name=='BPSK':return [(1.,0.,0),(-1.,0.,1)],1
    if name=='QPSK':return [(x/math.sqrt(2),y/math.sqrt(2),int(x<0)+2*int(y<0)) for x in (-1,1) for y in (-1,1)],2
    grid=[(x/math.sqrt(10),y/math.sqrt(10)) for x in (-3,-1,1,3) for y in (-3,-1,1,3)]
    if name=='16QAM':return [(x,y,int(x<0)+2*int(y<0)+4*int(abs(x)<.63)+8*int(abs(y)<.63)) for x,y in grid],4
    if name=='八点':return [(*grid[index],label) for index,label in zip([0,2,5,7,8,10,13,15],[1,5,4,7,0,6,2,3])],3
    if name=='交叉32点':
        m=load(model_dir/'mcs92_joint_model.json')
        return [(x/math.sqrt(20),y/math.sqrt(20),sum(v<<i for i,v in enumerate(bits))) for (x,y),bits in zip(m['points_integer_iq'],m['bit_labels'])],5
    raise ValueError('no independent modulation map')
def classify(x,y,plan):
    if 'points' in plan:
        dist=sorted(((x-a)**2+(y-b)**2,i) for i,(a,b) in enumerate(plan['points']))
        if len(dist)<2 or dist[1][0]-dist[0][0]<1e-8:raise ValueError('ambiguous candidate symbol at official point')
        return dist[0][1]
    tags={'I':x,'Q':y,'innerI':abs(x)-2/math.sqrt(10),'innerQ':abs(y)-2/math.sqrt(10)}
    value=0
    for i,t in enumerate(plan['mapping']):
        v=tags[t.lstrip('-')]*(-1 if t.startswith('-') else 1)
        if abs(v)<1e-8:raise ValueError('ambiguous symbol bit')
        value|=int(v<0)<<i
    return value
def physical_equivalence(model,ref,plan,entry,model_dir):
    try:
        if plan['resources']!=entry['resources_per_unit'] or plan['offset']!=0 or model['N']!=ref['N']:
            raise ValueError('resource or transmitted-coordinate mismatch')
        alphabet,w=official_symbols(entry['modulation'],model_dir)
        if len(plan['mapping'])!=w:raise ValueError('mismatched label width')
        table={truth:classify(x,y,plan) for x,y,truth in alphabet}
        if len(set(table.values()))!=len(table):raise ValueError('candidate symbol label is not one-to-one')
        b=table[0];cols=[table[1<<i]^b for i in range(w)]
        for val,out in table.items():
            predicted=b
            for i,col in enumerate(cols):
                if (val>>i)&1:predicted^=col
            if out!=predicted:raise ValueError('nonlinear symbol map requires separate code-space proof')
        transform=[[k for k,col in enumerate(cols) if (col>>j)&1] for j in range(w)]
        identity=(b==0 and cols==[1<<i for i in range(w)])
        if identity:res=equivalent(model,ref)
        else:
            rows=[]
            for r in model['rows']:
                row=set();rhs=0
                for idx in r:
                    symbol,label=divmod(idx,w)
                    rhs^=(b>>label)&1
                    for k in transform[label]:
                        col=symbol*w+k
                        if col>=ref['N']:raise ValueError('hypothesis depends on untransmitted tail slot')
                        row.symmetric_difference_update((col,))
                if rhs:raise ValueError('candidate defines different affine coset')
                rows.append(sorted(row))
            res=equivalent({'N':model['N'],'rows':rows},ref)
        return dict(res,matching_serialized_coordinates=identity,canonical_to_candidate_affine_offset=b,
                    canonical_to_candidate_affine_columns=cols)
    except (KeyError,ValueError) as exc:return dict(equivalent=False,reason=str(exc))
def audit(case):
    from .casework_v2 import MODELS
    g=load(case/'grade.json');ledger=load(case/'judge/ledger.json')
    if not (case/'judge/reference.json').exists():return {'equivalent':None}
    entry=next(x for x in load(MODELS/'ar4ja_observed_mcs.json')['formats'] if x['mcs']==ledger['target'])
    return physical_equivalence(load(case/'candidate.json'),load(case/'judge/reference.json'),g['proposal'],entry,MODELS)
if __name__=='__main__':
    import argparse,json
    p=argparse.ArgumentParser();p.add_argument('case',type=Path);a=p.parse_args();print(json.dumps(audit(a.case),indent=2))
