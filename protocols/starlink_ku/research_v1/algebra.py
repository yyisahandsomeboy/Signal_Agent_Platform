"""GF(2) row algebra in frozen transmitted-coordinate order."""
from .tables import _TABLE_7_3, _TABLE_7_4

def pivots(rows):
    basis = {}
    for row in rows:
        while row:
            key = row.bit_length() - 1
            if key not in basis:
                basis[key] = row
                break
            row ^= basis[key]
    return basis

def packed(rows):
    return [sum(1 << j for j in row) for row in rows]

def supports(bits):
    while bits:
        bit = bits & -bits
        yield bit.bit_length()-1
        bits ^= bit

def equivalent(h, g):
    if h['N'] != g['N']:
        return {'equivalent':False,'reason':'different transmitted lengths'}
    a, b = packed(h['rows']), packed(g['rows'])
    r, s = len(pivots(a)), len(pivots(b))
    u = len(pivots(a+b))
    return {'equivalent':r == s == u,'rank_candidate':r,'rank_reference':s,'rank_union':u}

def project(rows, mother_k, size, shorten, puncture, s_start=0, d_start=0):
    """Zero-shorten information coordinates, eliminate unknown parity coordinates."""
    if min(shorten,puncture,s_start,d_start)<0 or s_start+shorten>mother_k or d_start+puncture>size-mother_k:
        raise ValueError('invalid shortening or puncturing range')
    s=range(s_start,s_start+shorten)
    d=range(mother_k+d_start,mother_k+d_start+puncture)
    sent = [i for i in range(size) if i not in s and i not in d]
    n=len(sent)
    mapping={v:i for i,v in enumerate(sent)}
    mapping.update((v,n+i) for i,v in enumerate(d))
    hidden={}
    result=[]
    for row in rows:
        value=sum(1 << mapping[j] for j in row if j in mapping)
        while value >> n:
            key=value.bit_length()-1
            if key not in hidden:
                hidden[key]=value
                break
            value ^= hidden[key]
        else:
            if value:
                result.append(list(supports(value)))
    return {'N':n,'K':mother_k-shorten,'rows':result}

def construct(kb, m, shorten, puncture, s_start=0, d_start=0):
    if kb not in (2,4,8) or m not in (128,256,512,1024,2048,4096,8192) or (kb+3)*m>49152:
        raise ValueError('unsupported mother graph or work limit')
    cells=[(0,kb,(0,)),(0,kb+2,(0,1)),(1,kb-2,(0,)),(1,kb-1,(0,)),
           (1,kb+1,(0,)),(1,kb+2,(2,3,4)),(2,kb-2,(0,)),(2,kb-1,(5,6)),
           (2,kb+1,(7,8)),(2,kb+2,(0,))]
    for j in range((kb-2)//2):
        col=kb-4-2*j
        k=9+6*j
        cells.extend(((1,col,(k,k+1,k+2)),(1,col+1,(0,)),(2,col,(0,)),(2,col+1,(k+3,k+4,k+5))))
    rows=[set() for _ in range(3*m)]
    idx=m.bit_length()-8
    q=m//4
    for rb, cb, terms in cells:
        for term in terms:
            if term:
                theta, f0,f1=_TABLE_7_3[term]
                shifts=[a[idx] for a in (f0,f1,*_TABLE_7_4[term])]
            for i in range(m):
                v=i if not term else q*((theta+i//q)%4)+(shifts[i//q]+i)%q
                rows[rb*m+i].symmetric_difference_update((cb*m+v,))
    return project(rows,kb*m,(kb+3)*m,shorten,puncture,s_start,d_start)
