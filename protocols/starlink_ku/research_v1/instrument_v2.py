"""Restricted MCP analyst tools. No judge, target assets or credentials are read here."""
import json, math, os, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from research_v1.algebra import construct
from research_v1.measurement_v2 import digest,dump,load,metrics,read_iq
RUN=Path(os.environ['IQ_CASE']).resolve() if 'IQ_CASE' in os.environ else None
def serial(obj):return json.dumps(obj,sort_keys=True,separators=(',',':')).encode()
def i(a,b):return dict(type='integer',minimum=a,maximum=b)
def st(n):return dict(type='string',minLength=1,maxLength=n)
def arr(s,n):return dict(type='array',items=s,minItems=1,maxItems=n)
labels=arr(st(30),6)
common={'mapping':labels,'offset':i(0,32767),'resources':i(1,32768)}
SPEC={
 'observe':('Inspect complex observation envelope lengths, I/Q moments, allowed matrix resources, and a small sample. Independently infer modulation and bit count.',{}),
 'probe_library':('Test only the explicit opaque matrix IDs and signed serialized symbol labels you propose on development observations. InnerI means bit 1 for the small |I| level; "-" inverts the sign convention.',{'matrix_ids':arr(st(12),16),**common}),
 'probe_construction':('Construct CCSDS AR4JA mother graph with the specified kb and M. Shorten info bits at s_start; eliminate parity variables beginning at d_start. Supply counts in individual bits, then score your exact hypothesis.',{'kb':dict(type='integer',enum=[2,4,8]),'m':dict(type='integer',enum=[128,256,512,1024,2048,4096,8192]),'shorten':i(0,32768),'puncture':i(0,24576),'s_start':i(0,32767),'d_start':i(0,24575),**common}),
 'define_constellation':('Register complex symbol points normalized to RMS 1, in LSB-first serialized label order: points[i] is the complex symbol carrying label i. Use the returned identifier in mapping as its only element. Supports 2/4/8/16/32/64 points.',{'points':arr(arr(dict(type='number',minimum=-8,maximum=8),2),64)}),
 'decode_candidate':('Decode the three development words under one previously measured candidate, including independent re-encoding and deterministic shuffled-bit control.',{'candidate':st(24)}),
 'python_experiment':('Run your own Python stdlib program without network or host filesystem. /data/0.cf32 ... 2.cf32 contain your development envelopes as <ff complex samples; public case and catalog are also available in /data. Return short stdout.',{'source':st(5000)}),
 'freeze':('Seal one measured candidate with its tested boundary, serialized bit map, decoder, controls and thresholds. An independent judge opens the holdout after your process exits.',{'candidate':st(24)})}
def manifest():
    return [dict(name=n,description=desc,inputSchema=dict(type='object',properties=dict(args,reason=st(450),evidence_step=i(0,200)),required=list(args)+['reason','evidence_step'],additionalProperties=False)) for n,(desc,args) in SPEC.items()]
def check(value,s):
    t=s['type']
    if t=='number':return type(value) in (int,float) and math.isfinite(value) and s['minimum']<=value<=s['maximum']
    if t=='integer':return type(value)==int and s.get('minimum',-1)<=value<=s.get('maximum',100000) and ('enum' not in s or value in s['enum'])
    if t=='string':return type(value)==str and s.get('minLength',0)<=len(value)<=s.get('maxLength',500) and ('enum' not in s or value in s['enum'])
    return type(value)==list and s['minItems']<=len(value)<=s['maxItems'] and all(check(x,s['items']) for x in value)
def execute(name,a):
    dev=RUN/'development'
    if name=='observe':
        raw=(dev/'0.cf32').read_bytes();xy=read_iq(raw)
        return dict(case=load(dev/'case.json'),allowed_matrices=load(dev/'catalog.json'),
                    I_rms=(sum(x*x for x,y in xy)/len(xy))**.5,Q_rms=(sum(y*y for x,y in xy)/len(xy))**.5,
                    samples=[[round(x,3),round(y,3)] for x,y in xy[:18]])
    if name=='python_experiment':
        programs=RUN/'programs';programs.mkdir(exist_ok=True)
        script=programs/(digest(a['source'].encode())+'.py');script.write_text(a['source'])
        args=['bwrap','--unshare-all','--die-with-parent','--new-session','--clearenv','--ro-bind','/usr','/usr','--symlink','usr/lib','/lib','--symlink','usr/lib64','/lib64','--dev','/dev','--proc','/proc','--tmpfs','/tmp','--ro-bind',str(dev),'/data','--ro-bind',str(script),'/experiment.py','--chdir','/tmp','--','/usr/bin/prlimit','--as=268435456','--cpu=5','--fsize=65536','--nproc=16','--','/usr/bin/python3','-I','-B','/experiment.py']
        with tempfile.TemporaryFile() as out:
            child=subprocess.run(args,stdout=out,stderr=out,timeout=9)
            out.seek(0);msg=out.read(6000).decode(errors='replace')
        return dict(exit=child.returncode,output=msg,script_sha256=script.stem)
    if name=='define_constellation':
        points=a['points']
        if len(points) not in (2,4,8,16,32,64) or any(len(p)!=2 for p in points) or len({tuple(p) for p in points})!=len(points):raise ValueError('invalid points')
        name='points-'+digest(serial(points))[:16]
        (RUN/'constellations').mkdir(exist_ok=True)
        dump(RUN/'constellations'/(name+'.json'),points);return dict(mapping=[name])
    if name in ('freeze','decode_candidate'):
        cid=a['candidate']
        if len(cid)!=24 or any(c not in '0123456789abcdef' for c in cid): raise ValueError('invalid candidate ID')
        meta=load(RUN/'candidates'/(cid+'.json'))
        model=load(RUN/'matrices'/(meta['matrix_sha256']+'.json'))
        if digest(serial(model))!=meta['matrix_sha256']:raise ValueError('candidate artifact changed')
        if name=='decode_candidate':
            return {'development':[metrics((dev/(str(i)+'.cf32')).read_bytes(),model,meta['proposal'],True)[0] for i in range(3)]}
        dump(RUN/'candidate.json',model);dump(RUN/'freeze.json',meta)
        return dict(sealed=cid)
    catalog=load(dev/'catalog.json')
    fam={k:v for k,v in a.items() if k in ('kb','m','shorten','puncture','s_start','d_start')}
    if name=='probe_construction':
        if a['kb']*a['m']-a['shorten']<=0:raise ValueError('nonpositive K')
        options=[(fam,construct(**fam))]
    else:
        if any(k not in catalog for k in a['matrix_ids']):raise ValueError('matrix not in allowed library')
        options=[({'library_id':k},load(dev/(k+'.json'))) for k in a['matrix_ids']]
    response=[]
    for method,model in options:
        proposal=dict(mapping=a['mapping'],offset=a['offset'],resources=a['resources'],source=method,control='seeded_shuffle_v2')
        if len(a['mapping'])==1 and a['mapping'][0].startswith('points-'):
            tag=a['mapping'][0]
            if len(tag)!=23 or not all(c in '0123456789abcdef' for c in tag[7:]):raise ValueError('invalid constellation ID')
            points=load(RUN/'constellations'/(tag+'.json'))
            proposal.update(points=points,mapping=[str(i) for i in range(len(points).bit_length()-1)])
        try:
            reads=[metrics((dev/(str(i)+'.cf32')).read_bytes(),model,proposal) for i in range(3)]
        except ValueError as e:
            response.append(dict(source=method,error=str(e)));continue
        h=digest(serial(model));pid=digest(serial(proposal))
        fixed=dict(proposal=proposal,proposal_sha256=pid,matrix_sha256=h,measurement='normalized LLR, layered min-sum, 60 iterations, weight .8',requirements={'post_syndrome':0,'reencode':True,'changed_weight_fraction_max':.12,'shuffle_control_rate_min':.15,'shuffle_seed':684291},development=reads,software_sha256={p.name:digest(p.read_bytes()) for p in (Path(__file__).resolve().parent/'measurement_v2.py',Path(__file__).resolve().parent/'ldpc_decoder',Path(__file__).resolve().parent/'algebra.py',Path(__file__).resolve().parent/'tables.py')})
        cid=digest(serial(fixed))[:24]
        for sub in ('candidates','matrices'):(RUN/sub).mkdir(exist_ok=True)
        dump(RUN/'matrices'/(h+'.json'),model);dump(RUN/'candidates'/(cid+'.json'),fixed)
        response.append(dict(source=method,candidate=cid,development=reads))
    return {'results':response}
def call(name,a):
    path=RUN/'events.jsonl'
    steps=path.read_text().splitlines() if path.exists() else []
    step=len(steps)+1
    if (RUN/'freeze.json').exists() or step>48:return {'error':'run sealed or tool budget exhausted'}
    try:
        schema=next(s['inputSchema']['properties'] for s in manifest() if s['name']==name)
        if set(a)!=set(schema) or not all(check(a[k],v) for k,v in schema.items()):raise ValueError('invalid parameters')
        if (step==1 and a['evidence_step']!=0) or (step>1 and not 1<=a['evidence_step']<step):raise ValueError('cite a previous receipt')
        result=execute(name,a)
    except (ValueError,OSError,KeyError,StopIteration,subprocess.SubprocessError) as exc:
        result={'error':str(exc)[:180]}
    event=dict(step=step,time=time.time(),tool=name,args=a,result=result,actor='dsh_agent',reason=a.get('reason'),evidence_step=a.get('evidence_step'))
    with path.open('a') as out:out.write(json.dumps(event,ensure_ascii=False)+'\n')
    return dict(result,receipt=step)
if __name__=='__main__':
    for line in sys.stdin:
        m={}
        try:
            m=json.loads(line)
            if 'id' not in m:continue
            typ=m['method'];param=m.get('params',{})
            if typ=='initialize': res=dict(protocolVersion=param['protocolVersion'],capabilities={'tools':{}},serverInfo={'name':'phy-lab','version':'1'})
            elif typ=='tools/list':res={'tools':manifest()}
            elif typ=='tools/call':
                r=call(param['name'],param['arguments']);res={'content':[{'type':'text','text':json.dumps(r,ensure_ascii=False)}],'isError':'error' in r}
            elif typ=='ping':res={}
            else:raise ValueError('unsupported request')
            msg=dict(jsonrpc='2.0',id=m['id'],result=res)
        except (ValueError,KeyError):msg={'jsonrpc':'2.0','id':m.get('id'),'error':{'code':-32603,'message':'invalid MCP request'}}
        print(json.dumps(msg),flush=True)
