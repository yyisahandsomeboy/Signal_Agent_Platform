"""Run an isolated DSH analyst then grade its single frozen submission."""
import argparse, fcntl, json, os, shutil, signal, subprocess, sys, threading, time
from pathlib import Path
from .casework import grade
from .measurement import digest,dump,load
HERE=Path(__file__).resolve().parent
APP=Path.home()/'Desktop/LuoYu/Project/Deepseek_harness/app'
NODE=Path.home()/'.local/opt/node-v24.22.3-linux-x64/bin'
def dispatch(stream,out):
    for line in stream:
        try:d=json.loads(line)
        except ValueError:continue
        if d.get('type') in ('tool_call','tool_result'):
            out.write(json.dumps({k:d[k] for k in ['type','callId','tool','status'] if k in d})+'\n');out.flush()
def run(case,timeout=360):
    case=Path(case).resolve()
    with (case/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if (case/'grade.json').exists():return load(case/'grade.json')
        if (case/'freeze.json').exists():return grade(case)
        state=case/'state'
        if state.exists():raise ValueError('consumed analyst launch; preserve original and start a fresh case')
        profile=state/'profiles/headless';profile.mkdir(parents=True)
        for name in ('package.json','cordis.yml','pnpm-workspace.yaml'):shutil.copyfile(APP/'state/profiles/headless'/name,profile/name)
        (profile/'cordis.patch.yml').write_text('[]\n')
        (state/'.credentials.yaml').symlink_to(APP/'state/.credentials.yaml')
        cwd=case/'workspace';cwd.mkdir()
        disabled='tool-plugin-manager tool-working-directory tool-bash tool-pwsh tool-jobs tool-fs tool-fs-search tool-web tool-subagent tool-subagent-fork tool-subagent-control tool-workflow tool-todo tool-goal tool-skill skill-filesystem agent-instructions'.split()
        patch=[{'id':x,'disabled':True} for x in disabled]+[{'id':x,'disabled':False} for x in ('credentials','authorization','deepseek-account')]
        patch.append({'insert':[{'id':'research-guard','name':str(HERE/'guard.mjs')},{'id':'instruments','name':'@deepseek-ai/dsh-mcp-client','config':{'serverName':'lab','transport':'stdio','command':sys.executable,'args':['-B',str(HERE/'instrument.py')]}}]})
        layer=case/'research.patch.yml';layer.write_text(json.dumps(patch))
        env={k:v for k,v in os.environ.items() if k in ('HOME','USER','LANG','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS','HTTPS_PROXY','HTTP_PROXY','NO_PROXY','https_proxy','http_proxy','no_proxy')}
        env.update(PATH=str(NODE)+':'+os.defpath,DSH_HOME=str(state),DSH_TELEMETRY_DISABLED='1',IQ_CASE=str(case))
        start=time.time()
        dump(case/'status.json',{'phase':'running','started':start,'prompt_sha256':digest((HERE/'prompt.txt').read_bytes())})
        try:
            with (HERE/'prompt.txt').open() as stdin,(case/'diagnostics.log').open('w') as err,(case/'dispatch.jsonl').open('w') as out:
                child=subprocess.Popen([str(APP/'node_modules/.bin/dsh'),'--profile','headless','--patch',str(layer),'--json','--approval-policy','never','-'],cwd=cwd,env=env,stdin=stdin,stdout=subprocess.PIPE,stderr=err,start_new_session=True,text=True)
                thread=threading.Thread(target=dispatch,args=(child.stdout,out),daemon=True);thread.start()
                try:child.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid,signal.SIGKILL);child.wait()
                    if not (case/'freeze.json').exists():raise ValueError('DSH time budget exhausted before freeze')
                finally:thread.join(timeout=5)
            if not (case/'freeze.json').exists():raise ValueError('DSH ended without a frozen candidate; inspect receipts or provider diagnostics')
            result=grade(case)
            dump(case/'status.json',{'phase':'graded','elapsed_s':round(time.time()-start,2),'verdict':result['status']})
            return result
        except Exception as err:
            dump(case/'status.json',{'phase':'failed','reason':str(err)[:200],'elapsed_s':round(time.time()-start,2)})
            raise
def main():
    p=argparse.ArgumentParser();p.add_argument('case',type=Path);p.add_argument('--timeout',type=int,default=360)
    a=p.parse_args();os.umask(0o077)
    v=run(a.case,a.timeout);print(v['mode'],v['status'],v['reference_verdict'])
if __name__=='__main__':main()
