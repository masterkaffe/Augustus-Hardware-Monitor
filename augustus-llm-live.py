#!/usr/bin/env python3
"""Single central read-only live LLM sampler (approximately once per second)."""
import json
import os
import pathlib
import subprocess
import tempfile
import time

ROOT = pathlib.Path("/run/augustus-temp")
DEST = ROOT / "llm-live"
HOST = os.environ.get("AUGUSTUS_LLM_HOST", "martin@192.168.10.68")
KEY = os.environ.get("AUGUSTUS_LLM_KEY", "/root/.ssh/augustus-gpu-monitor")
REMOTE = r"""
import glob, json, os, urllib.request, urllib.error
def flag(args, key, default=''):
    for i, arg in enumerate(args):
        if arg == key and i + 1 < len(args): return args[i+1]
        if arg.startswith(key+'='): return arg.split('=',1)[1]
    return default
# Discover CPU-only llama.cpp independently of the GPU/Comfy workload.
cpu_info=None
for cpu_path in glob.glob('/proc/[0-9]*/cmdline'):
    try:
        with open(cpu_path,'rb') as fp:
            cpu_args=[a.decode('utf8','replace') for a in fp.read().split(b'\x00') if a]
        if not cpu_args or os.path.basename(cpu_args[0]) != 'llama-server':
            continue
        cpu_alias=flag(cpu_args,'--alias',os.path.basename(flag(cpu_args,'--model','llama.cpp')))
        cpu_only=('--device' in cpu_args and flag(cpu_args,'--device')=='none') or flag(cpu_args,'--n-gpu-layers')=='0' or cpu_alias.endswith('-cpu')
        if not cpu_only:
            continue
        cpu_info={'model':cpu_alias[:60],'status':'Server läuft',
                  'rate':'Nicht verfügbar (--metrics aus)' if '--metrics' not in cpu_args else 'Messung nicht verfügbar'}
        break
    except (OSError, ValueError):
        continue
print(json.dumps({'cpu_info':cpu_info}))
errors=[]
for path in glob.glob('/proc/[0-9]*/cmdline'):
    try:
        with open(path,'rb') as fp:
            args=[a.decode('utf8','replace') for a in fp.read().split(b'\x00') if a]
        if not args or os.path.basename(args[0]) != 'llama-server': continue
        pid=int(path.split('/')[2])
        port=int(flag(args,'--port',flag(args,'-p','8080')))
        if not 1 <= port <= 65535: continue
        base='http://127.0.0.1:%d' % port
        with urllib.request.urlopen(base+'/metrics',timeout=1.5) as resp:
            raw=resp.read(131072).decode('utf8','replace')
        counts={'llamacpp:tokens_predicted_total':None,
                'llamacpp:prompt_tokens_total':None,
                'llamacpp:requests_processing':None}
        for line in raw.splitlines():
            bits=line.split()
            if len(bits)==2 and bits[0] in counts:
                try: counts[bits[0]]=float(bits[1])
                except ValueError: pass
        if counts['llamacpp:tokens_predicted_total'] is None: continue
        task=None; decoded=None; slot_active=False
        try:
            with urllib.request.urlopen(base+'/slots',timeout=1.5) as resp:
                slots=json.load(resp)
            if isinstance(slots,list):
                for slot in slots:
                    if not slot.get('is_processing'):
                        continue
                    next_token=slot.get('next_token')
                    if isinstance(next_token,list):
                        next_token=next((x for x in next_token if isinstance(x,dict)),{})
                    if not isinstance(next_token,dict):
                        next_token={}
                    task=slot.get('id_task')
                    decoded=next_token.get('n_decoded')
                    slot_active=True
                    break
        except (OSError,ValueError,TypeError,KeyError): pass
        model=flag(args,'--alias',os.path.basename(flag(args,'--model','llama.cpp')))
        print(json.dumps({'pid':pid,'port':port,'model':model[:80],
            'gen':counts['llamacpp:tokens_predicted_total'],
            'prompt':counts['llamacpp:prompt_tokens_total'],
            'active':counts['llamacpp:requests_processing'],
            'slot_active':slot_active,'task':task,'decoded':decoded}))
        break
    except (OSError,ValueError,IndexError,TimeoutError) as exc:
        errors.append(type(exc).__name__+': '+str(exc)[:80])
        continue
else:
    # Run entirely inside plex via the existing SSH command. Never expose
    # the key, API response body, or Authorization header in SSH output.
    import shlex
    key=''
    try:
        with open('/etc/llama-swap/llama-swap.env',encoding='utf8') as fp:
            for line in fp:
                line=line.strip()
                if not line or line.startswith('#'):
                    continue
                if line.startswith('export '):
                    line=line[7:].lstrip()
                name,sep,value=line.partition('=')
                if sep and name.strip()=='LLAMA_SWAP_API_KEY':
                    parts=shlex.split(value,comments=True)
                    key=parts[0] if len(parts)==1 else ''
                    break
    except (OSError,ValueError) as exc:
        print(json.dumps({'mode':'auth_error','detail':'Key-Datei nicht lesbar'}))
    if key:
        req=urllib.request.Request(
            'http://127.0.0.1:8081/comfyui/queue',
            headers={'Authorization':'Bearer '+key, 'Accept':'application/json'},
            method='GET')
        try:
            with urllib.request.urlopen(req,timeout=1.2) as response:
                queue=json.load(response)
            running=queue.get('queue_running') if isinstance(queue,dict) else None
            pending=queue.get('queue_pending') if isinstance(queue,dict) else None
            if not isinstance(running,list) or not isinstance(pending,list):
                print(json.dumps({'mode':'proxy_unknown','detail':'Unbekanntes Queue-Format'}))
            else:
                job=''
                if running and isinstance(running[0],list) and len(running[0])>1:
                    job=str(running[0][1])[:12]
                print(json.dumps({'mode':'comfy','port':8081,'running':len(running),
                                  'pending':len(pending),'job':job}))
        except urllib.error.HTTPError as exc:
            if exc.code in (401,403):
                print(json.dumps({'mode':'auth_error','detail':'HTTP %d: API-Key abgelehnt' % exc.code}))
            elif exc.code==503:
                detail=exc.read(128).decode('utf8','replace').strip()
                if 'inactive' in detail.lower():
                    print(json.dumps({'mode':'comfy_inactive'}))
                else:
                    print(json.dumps({'mode':'comfy_switching','detail':detail[:80] or 'GPU busy'}))
            else:
                print(json.dumps({'mode':'proxy_unknown','detail':'HTTP %d' % exc.code}))
        except (OSError,ValueError,TypeError,TimeoutError) as exc:
            print(json.dumps({'mode':'proxy_unreachable','detail':type(exc).__name__}))
    elif not errors:
        print(json.dumps({'mode':'auth_error','detail':'LLAMA_SWAP_API_KEY nicht lesbar oder leer'}))
    else:
        print(json.dumps({'mode':'auth_error','detail':'LLAMA_SWAP_API_KEY nicht lesbar oder leer'}))

"""

def publish(rows, cpu=None):
    if isinstance(cpu,dict):
        rows=list(rows)
        rows.append(("LLM CPU",cpu.get("model","?")))
        rows.append(("CPU-Status",cpu.get("status","Unbekannt")))
        rows.append(("CPU Token/s",cpu.get("rate","Nicht verfügbar")))
    ROOT.mkdir(mode=0o755,parents=True,exist_ok=True)
    fd,path=tempfile.mkstemp(prefix="llm-live.tmp.",dir=str(ROOT),text=True)
    try:
        os.fchmod(fd,0o644)
        with os.fdopen(fd,'w') as out:
            out.write("\033[1mKI LIVE – KIPlex [VM 108]\033[0m\n")
            for label,value in rows:
                out.write("  %-34s %s\n" % (label,value))
            out.write("\n")
        os.replace(path,DEST)
    finally:
        try: os.unlink(path)
        except FileNotFoundError: pass

last_vm_check=0.0
vm_running=False

def fetch():
    global last_vm_check,vm_running
    try:
        now=time.monotonic()
        if now-last_vm_check > 30.0:
            vm=subprocess.run(["qm","status","108"],capture_output=True,text=True,timeout=2)
            vm_running="status: running" in vm.stdout
            last_vm_check=now
        if not vm_running: return None
        cmd=["ssh","-i",KEY,"-o","BatchMode=yes","-o","ConnectTimeout=2",
             "-o","LogLevel=ERROR",HOST,"python3 -"]
        proc=subprocess.run(cmd,input=REMOTE,capture_output=True,text=True,timeout=5)
        if proc.returncode:
            return {"error": "SSH/Remote: "+(proc.stderr.strip() or "Exit "+str(proc.returncode))[:120]}
        output=[json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
        if not output:
            return {"error":"Leere Antwort"}
        current=output[-1]
        if output and isinstance(output[0],dict) and "cpu_info" in output[0]:
            current["cpu_info"]=output[0]["cpu_info"]
        return current
    except (subprocess.TimeoutExpired,OSError,ValueError,IndexError) as exc:
        return {"error": type(exc).__name__+": "+str(exc)[:120]}

def main():
    previous=None
    while True:
        started=time.monotonic()
        current=fetch()
        now=time.monotonic()
        if current is None:
            publish([("Status","VM 108 gestoppt")])
            previous=None
        elif current.get("mode")=="auth_error":
            publish([("GPU-Queue","Authentifizierung fehlgeschlagen"),
                     ("Diagnose",current.get("detail","API-Key nicht lesbar")[:100])], current.get("cpu_info"))
            previous=None
        elif current.get("mode")=="comfy_inactive":
            publish([("GPU-Queue","Erreichbar"),
                     ("ComfyUI","Nicht aktiv"),
                     ("Status","Kein ComfyUI-Renderjob aktiv"),
                     ("Diagnose","GPU-Queue meldet ComfyUI inactive")], current.get("cpu_info"))
            previous=None
        elif current.get("mode")=="comfy_switching":
            publish([("GPU-Queue","Erreichbar"),
                     ("Status","GPU-Umschaltung / beschäftigt"),
                     ("Diagnose",current.get("detail","HTTP 503")[:100])], current.get("cpu_info"))
            previous=None
        elif current.get("mode") in ("proxy_unknown","proxy_unreachable","comfy_unknown"):
            publish([("Status","ComfyUI-Status nicht verfügbar"),
                     ("Diagnose",current.get("detail","Queue nicht erreichbar")[:100])], current.get("cpu_info"))
            previous=None
        elif not current or current.get("error"):
            publish([("Status","Keine KI-Metriken erreichbar"),
                     ("Diagnose",str(current.get("error","Leere Antwort"))[:110])], current.get("cpu_info"))
            previous=None
        elif current.get("mode")=="comfy":
            running=int(current.get("running",0))
            pending=int(current.get("pending",0))
            if running:
                status="ComfyUI rendert (%d Job%s)" % (running,"s" if running!=1 else "")
            elif pending:
                status="ComfyUI: Aufträge warten"
            else:
                status="ComfyUI bereit / Leerlauf"
            rows=[("Status",status),
                  ("Sampling","– (keine Progress-Events)" if running else "–"),
                  ("ComfyUI-Warteschlange","%d aktiv / %d wartend" % (running,pending)),
                  ("Diagnose","Queue über Port %s (lesend)" % current.get("port","?"))]
            if current.get("job"):
                rows.insert(2,("Job-ID",str(current["job"])))
            publish(rows, current.get("cpu_info"))
            previous=None
        else:
            active=bool(current.get("active") or current.get("slot_active"))
            gen="Messung läuft ..."
            prompt="Messung läuft ..."
            if not active:
                gen=prompt="0.0 Token/s"
            elif previous and current["pid"]==previous[0]["pid"] and current["port"]==previous[0]["port"]:
                old,t0=previous
                elapsed=now-t0
                if elapsed>0:
                    task=current.get("task")
                    decoded=current.get("decoded")
                    prev_decoded=old.get("decoded")
                    if task is not None and task==old.get("task") and isinstance(decoded,int) and isinstance(prev_decoded,int) and decoded>=prev_decoded:
                        gen="%.1f Token/s" % ((decoded-prev_decoded)/elapsed)
                    elif task is not None:
                        gen="0.0 Token/s (Startphase)"
                    elif current.get("gen") is not None and old.get("gen") is not None and current["gen"]>=old["gen"]:
                        gen="%.1f Token/s (Zähler)" % ((current["gen"]-old["gen"])/elapsed)
                    if current.get("prompt") is not None and old.get("prompt") is not None and current["prompt"]>=old["prompt"]:
                        prompt="%.1f Token/s" % ((current["prompt"]-old["prompt"])/elapsed)
            publish([("Modell",current.get("model","?")),
                     ("Generierung (ca. 1 s)",gen),
                     ("Prompt-Zähler (ca. 1 s)",prompt),
                     ("Status","Anfrage aktiv" if active else "Bereit")], current.get("cpu_info"))
            previous=(current,now)
        time.sleep(max(0.1,1.0-(time.monotonic()-started)))

if __name__=="__main__":
    main()
