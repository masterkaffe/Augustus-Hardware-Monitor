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
    # Read-only proxy status: /comfyui/queue is explicitly whitelisted
    # for GET and returns 503 while ComfyUI is inactive or switching.
    proxy_result=None
    try:
        req=urllib.request.Request(
            'http://127.0.0.1:8081/comfyui/queue',
            headers={'Accept':'application/json'},method='GET')
        with urllib.request.urlopen(req,timeout=1.2) as response:
            queue=json.load(response)
        if isinstance(queue,dict):
            running=queue.get('queue_running')
            pending=queue.get('queue_pending')
            if isinstance(running,list) and isinstance(pending,list):
                job=''
                if running and isinstance(running[0],list) and len(running[0])>1:
                    job=str(running[0][1])[:12]
                proxy_result={'mode':'comfy','port':8081,
                              'running':len(running),'pending':len(pending),'job':job}
            else:
                proxy_result={'mode':'proxy_unknown','detail':'Unbekanntes Queue-Format'}
    except urllib.error.HTTPError as exc:
        detail=exc.read(160).decode('utf8','replace').strip()
        if exc.code==503 and 'inactive' in detail.lower():
            proxy_result={'mode':'comfy_inactive'}
        elif exc.code==503:
            proxy_result={'mode':'comfy_switching','detail':detail[:80]}
        else:
            proxy_result={'mode':'proxy_unknown',
                          'detail':'HTTP %d %s' % (exc.code,detail[:60])}
    except (OSError,ValueError,TimeoutError) as exc:
        proxy_error=type(exc).__name__+': '+str(exc)[:70]
    if proxy_result is not None:
        print(json.dumps(proxy_result))
    else:
        # Fallback for direct installations not using gpu-queue.
        candidate_ports=[8188]
        comfy_detected=False
        for proc in glob.glob('/proc/[0-9]*/cmdline'):
            try:
                with open(proc,'rb') as fp:
                    parts=[p.decode('utf8','replace') for p in fp.read().split(b'\\x00') if p]
                joined=' '.join(parts).lower()
                if ('comfyui' not in joined and 'comfy' not in joined) or not parts:
                    continue
                comfy_detected=True
                port=int(flag(parts,'--port','8188'))
                if 1 <= port <= 65535 and port not in candidate_ports:
                    candidate_ports.insert(0,port)
            except (OSError,ValueError):
                continue
        for port in candidate_ports[:5]:
            try:
                with urllib.request.urlopen('http://127.0.0.1:%d/queue' % port,timeout=0.8) as resp:
                    queue=json.load(resp)
                running=queue.get('queue_running') if isinstance(queue,dict) else None
                pending=queue.get('queue_pending') if isinstance(queue,dict) else None
                if not isinstance(running,list) or not isinstance(pending,list):
                    continue
                job=''
                if running and isinstance(running[0],list) and len(running[0])>1:
                    job=str(running[0][1])[:12]
                print(json.dumps({'mode':'comfy','port':port,'running':len(running),
                                  'pending':len(pending),'job':job}))
                break
            except (OSError,ValueError,TypeError):
                continue
        else:
            if comfy_detected:
                print(json.dumps({'mode':'comfy_unknown','detail':'ComfyUI-Prozess erkannt, Queue nicht erreichbar'}))
            else:
                print(json.dumps({'mode':'proxy_unreachable','detail':proxy_error}))

"""

def publish(rows):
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
        return json.loads(proc.stdout.strip().splitlines()[-1])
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
        elif current.get("mode")=="comfy_inactive":
            publish([("GPU-Queue","Erreichbar"),
                     ("ComfyUI","Nicht aktiv"),
                     ("Status","Kein ComfyUI-Renderjob aktiv"),
                     ("Diagnose","GPU-Queue meldet ComfyUI inactive")])
            previous=None
        elif current.get("mode")=="comfy_switching":
            publish([("GPU-Queue","Erreichbar"),
                     ("Status","GPU-Umschaltung / beschäftigt"),
                     ("Diagnose",current.get("detail","HTTP 503")[:100])])
            previous=None
        elif current.get("mode") in ("proxy_unknown","proxy_unreachable","comfy_unknown"):
            publish([("Status","ComfyUI-Status nicht verfügbar"),
                     ("Diagnose",current.get("detail","Queue nicht erreichbar")[:100])])
            previous=None
        elif not current or current.get("error"):
            publish([("Status","Keine KI-Metriken erreichbar"),
                     ("Diagnose",str(current.get("error","Leere Antwort"))[:110])])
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
                  ("ComfyUI-Warteschlange","%d aktiv / %d wartend" % (running,pending)),
                  ("Diagnose","Queue über Port %s (lesend)" % current.get("port","?"))]
            if current.get("job"):
                rows.insert(2,("Job-ID",str(current["job"])))
            publish(rows)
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
                     ("Status","Anfrage aktiv" if active else "Bereit")])
            previous=(current,now)
        time.sleep(max(0.1,1.0-(time.monotonic()-started)))

if __name__=="__main__":
    main()
