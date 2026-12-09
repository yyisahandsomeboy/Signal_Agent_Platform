"""Known-code decoder and resource ledger. All inputs are measured frame streams."""
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np
from .run import ROOT, event, save

sys.path.insert(0,str(ROOT/'upstream/tools'))
from verify_mcs35 import inverse_parity

MODEL_DIR=ROOT/'upstream/matlab/protocol_receiver/models'

def constellations():
    level=np.arange(-3,4,2)/np.sqrt(10)
    square=(level[:,None]+1j*level).ravel()
    quad=np.exp(1j*(np.pi/4+np.pi/2*np.arange(4)))
    model=json.loads((MODEL_DIR/'mcs92_joint_model.json').read_text())
    xy=np.asarray(model['points_integer_iq'])
    return {'BPSK':(np.array([1,-1]),np.array([[0],[1]],bool)),
            'QPSK':(quad,(np.array([0,2,3,1])[:,None]&[2,1])>0),
            '八点':(square[[0,2,5,7,8,10,13,15]],(np.array([1,5,4,7,0,6,2,3])[:,None]&[1,2,4])>0),
            '16QAM':(square,np.stack((square.real<0,square.imag<0,abs(square.real)<2/np.sqrt(10),abs(square.imag)<2/np.sqrt(10)),axis=1)),
            '交叉32点':((xy[:,0]+1j*xy[:,1])/np.sqrt(20),np.asarray(model['bit_labels'],dtype=bool))}

class Decoder:
    def __init__(self, hidden):
        catalog=json.loads((MODEL_DIR/'ar4ja_observed_mcs.json').read_text())
        self.config={x['mcs']:dict(x,verification_tier=x.get('verification_tier','tier_3_cross_capture_verified')) for x in catalog['formats'] if x['mcs'] not in hidden}
        all_rows=json.loads((MODEL_DIR/catalog['matrices_path']).read_text())
        allowed={x['H_sha256'] for x in self.config.values()}
        self.rows={k:v['H_support_0based'] for k,v in all_rows.items() if k in allowed}
        self.alphabets=constellations()
        self.worker=subprocess.Popen([str(Path(__file__).resolve().parent/'ldpc_worker')],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        self.loaded=set()

    def close(self):
        self.worker.stdin.close()
        if self.worker.wait():raise RuntimeError('LDPC worker failed')

    @lru_cache(maxsize=None)
    def graph(self,mcs):
        conf=self.config[mcs];rows=self.rows[conf['H_sha256']]
        groups=defaultdict(list);syscols=[];k=conf['K']
        for ids in rows:
            groups[len(ids)].append(ids)
            syscols.append([i for i in ids if i<k])
        width=max(map(len,syscols))
        columns=np.full((len(rows),width),k,dtype='i4')
        for i,s in enumerate(syscols):columns[i,:len(s)]=s
        return [np.asarray(g,dtype='i4') for g in groups.values()],columns

    @lru_cache(maxsize=None)
    def inv(self,digest,k):
        return inverse_parity(self.rows[digest],k)

    def llr(self,mcs,z):
        cfg=self.config[mcs];points,labels=self.alphabets[cfg['modulation']]
        z=z/np.sqrt(max(np.mean(abs(z)**2),1e-12))
        distance=abs(z[:,None]-points)**2/.04
        return np.column_stack([distance[:,one].min(1)-distance[:,~one].min(1) for one in labels.T]).ravel()[:cfg['N']]

    def decode(self,mcs,z):
        cfg=self.config[mcs];k=cfg['K'];n=cfg['N'];rows=self.rows[cfg['H_sha256']]
        L=self.llr(mcs,z);hard=L<0;groups,columns=self.graph(mcs)
        if L.size!=n:raise ValueError('incomplete word extraction')
        if mcs not in self.loaded:
            offsets=np.r_[0,np.cumsum([len(r) for r in rows])].astype('<i4')
            ids=np.asarray([j for r in rows for j in r],dtype='<i4')
            self.worker.stdin.write(struct.pack('<7i',1,mcs,n,k,n,len(rows),len(ids))+offsets.tobytes()+ids.tobytes())
            self.loaded.add(mcs)
        initial=sum(int(np.bitwise_xor.reduce(hard[g],axis=1).sum()) for g in groups)
        self.worker.stdin.write(struct.pack('<8i4f',2,mcs,0,60,0,1,1,0,1.,.85,.8,.8)+L.astype('<f4').tobytes())
        self.worker.stdin.flush()
        final,it=struct.unpack('<2i',self.worker.stdout.read(8))
        stats=dict(initial_syndrome=initial,final_syndrome=final,iteration_of_best=it,iteration_limit=60,decoder='layered-minsum',matrix_ref=cfg['H_sha256'])
        if final and getattr(self,'retry_close',False) and final<=16:
            # Retry weak near-codewords with reduced LLR saturation; no side labels.
            baseline=final
            retry=np.clip(L*.30,-14.,14.).astype('<f4')
            self.worker.stdin.write(struct.pack('<8i4f',2,mcs,0,50,0,2,2,0,1.,.85,.8,1.)+retry.tobytes())
            self.worker.stdin.flush()
            final,it=struct.unpack('<2i',self.worker.stdout.read(8))
            stats.update(retry_initial_final_syndrome=baseline,final_syndrome=final,iteration_of_best=it,iteration_limit=50,decoder='layered-sum-product-soft-retry')
        if final:return None,stats
        raw=self.worker.stdout.read(n)
        if len(raw)!=n:raise RuntimeError('short native decoder reply')
        word=np.frombuffer(raw,dtype='u1').astype(bool);info=word[:k]
        rhs=np.bitwise_xor.reduce(np.r_[info,False][columns],axis=1)
        value=int.from_bytes(np.packbits(rhs,bitorder='little').tobytes(),'little')
        parity=np.fromiter(((value&row).bit_count()&1 for row in self.inv(cfg['H_sha256'],k)),bool,n-k)
        stats['reencoded']=bool(np.array_equal(parity,word[k:]))
        stats['hard_disagreements']=int(np.sum(word!=hard))
        stats['mean_signed_llr']=float(np.mean(np.where(word,-L,L)))
        return (word if stats['reencoded'] else None),stats

    def anchor(self,grid,start,quantity,next_entry):
        m=int(next_entry['index8']);count=int(next_entry['quantity'])
        if start is None or m not in self.config or count<2 or quantity<1:return None,[]
        # Only candidate widths of *available* formats enter this bounded search.
        widths={x['resources_per_unit'] for x in self.config.values()}
        q=self.config[m]['resources_per_unit'];groups,_=self.graph(m)
        proposed={start+w*quantity for w in widths}
        scans=sorted({pos+d for pos in proposed for d in (-1,0,1) if 0<=pos+d and pos+d+2*q<=len(grid)})
        scores=[]
        for pos in scans:
            fraction=[]
            for j in range(2):
                hard=self.llr(m,grid[pos+j*q:pos+(j+1)*q])<0
                subset=[g[:96] for g in groups]
                fraction.append(sum(np.bitwise_xor.reduce(hard[g],axis=1).sum() for g in subset)/sum(map(len,subset)))
            scores.append(dict(start=int(pos),mean_failed_fraction=float(np.mean(fraction))))
        order=sorted(scores,key=lambda x:x['mean_failed_fraction'])
        if len(order)<2 or order[0]['start'] not in proposed or order[0]['mean_failed_fraction']>=.25:return None,order[:4]
        # QC parity checks can be nearly shift-invariant. Execute close rivals
        # on both words, including both one-resource slips, before accepting.
        pos=order[0]['start']; accepted=[]
        for row in order:
            trial=row['start']
            if abs(trial-pos)>1 and row['mean_failed_fraction']>min(.25,order[0]['mean_failed_fraction']+.08):continue
            reads=[self.decode(m,grid[trial+j*q:trial+(j+1)*q])[1] for j in range(2)]
            row['confirmed_with']=reads
            if all(x.get('reencoded') and x['mean_signed_llr']>0 for x in reads):accepted.append(trial)
        evidence=[r for r in order if 'confirmed_with' in r]
        return (pos if accepted==[pos] else None),evidence

def finish(out,inputs,meta,hidden,*,shared_decoder=None,quiet=False):
    (out/'bits').mkdir(exist_ok=True)
    frames=[];allocations=[];words=[]
    decoder=shared_decoder or Decoder(hidden)
    try:
        for i,fr in enumerate(meta['frames']):
            fid=fr.get('frame_id',f'T{i:02d}');raw=np.memmap(out/fr['soft_ref'],dtype='<c8',mode='r')
            frame=dict(fr,frame_id=fid)
            if fr.get('raw_start') is not None:
                frame.update(raw_start_observed=max(0,fr['raw_start']),missing_initial_samples=max(0,-fr['raw_start']))
            frames.append(frame)
            for group in ('first','second'):
                h=fr.get(group)
                if not h or not h['accepted']:continue
                entries=h['fields']['entries']
                if isinstance(entries,dict):entries=[entries]
                pos=h['end_r0']+1
                for aidx,entry in enumerate(entries):
                    m=int(entry['index8']);cnt=int(entry['quantity']);cfg=decoder.config.get(m)
                    key=dict(frame_id=fid,header_group=group,allocation_id=aidx,mcs=m)
                    q=cfg['resources_per_unit'] if cfg else None
                    endpoint=pos+q*cnt if pos is not None and q is not None else None
                    evidence='registered profile' if cfg else 'unresolved length'
                    trials=[]
                    if not cfg and pos is not None and cnt>0:
                        if aidx==len(entries)-1 and group=='first' and fr.get('second'):
                            endpoint=fr['second']['start_r0'];evidence='independently accepted second configuration header'
                        elif aidx+1<len(entries):
                            endpoint,trials=decoder.anchor(raw,pos,cnt,entries[aidx+1])
                            if endpoint is not None:evidence='multiple real words of following known allocation, offset controls'
                        if endpoint is not None and endpoint>pos and (endpoint-pos)%cnt==0:q=(endpoint-pos)//cnt
                    alloc=dict(**key,quantity=cnt,soft_ref=fr['soft_ref'],resource_start=pos,resource_end=endpoint,
                               envelope_end=len(raw),profile_status='known' if cfg else 'unknown',boundary_evidence=evidence,anchor_trials=trials)
                    allocations.append(alloc)
                    for j in range(cnt):
                        b=pos+j*q if pos is not None and q is not None else None
                        end=b+q if b is not None else None
                        word=dict(**key,word_ordinal=j,resource_start=b,resource_end=end,soft_ref=fr['soft_ref'],
                                  envelope_start=pos,envelope_end=endpoint if endpoint is not None else len(raw),
                                  evidence_role='received',profile_status=alloc['profile_status'],decode_status='unresolved',
                                  info_bit_length=None,codeword_bit_length=None,info_ref=None,codeword_ref=None)
                        if b is not None and cfg and 0<=b<end<=len(raw):
                            bits,stats=decoder.decode(m,raw[b:end]);word.update(stats)
                            word.update(info_bit_length=cfg['K'],codeword_bit_length=cfg['N'])
                            word['decode_status']='failed' if bits is None else 'decoded'
                            if bits is not None:
                                stem=f'bits/{fid}-{group}-{aidx}-{j}'
                                for name,buf in [('info',bits[:cfg['K']]),('codeword',bits)]:
                                    target=stem+'-'+name+'.bin';np.packbits(buf,bitorder='big').tofile(out/target);word[name+'_ref']=target
                        else:
                            word['reason']='unknown profile' if not cfg else 'resource range not established'
                        words.append(word)
                    pos=endpoint
            if not quiet:event(out,'decode','Frame resource and codeword ledger updated',frame=fid,words=len(words))
    finally:
        if shared_decoder is None:decoder.close()
    counts=dict(frames=len(frames),allocations=len(allocations),declared=len(words),decoded=sum(w['decode_status']=='decoded' for w in words),
                attempted=sum(w['decode_status'] in ('decoded','failed') for w in words))
    result=dict(schema_version=1,input=inputs,frames=frames,allocations=allocations,words=words,counts=counts,
                coordinate_convention='zero-based half-open r0: ascending active nonpilot frequency within OFDM payload symbol; 1004 resources per symbol; input sample zero is time zero',
                bit_packing='MSB-first; received-coordinate systematic bits then transmitted parity bits; information bits before descrambling',
                coverage={k:v for k,v in meta.items() if k!='frames'},artifacts={'frontend':'frontend.json','events':'events.jsonl'})
    save(out/'result.json',result)
