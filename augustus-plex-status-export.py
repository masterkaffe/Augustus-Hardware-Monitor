#!/usr/bin/env python3
"""Read-only ComfyUI status exporter. The API key never leaves this process."""
import json
import os
from pathlib import Path
import tempfile
import time
from urllib import error, request

DEST = Path("/run/augustus-ki/status.json")
URL = "http://127.0.0.1:8081/comfyui/queue"

def probe():
    key = os.environ.get("LLAMA_SWAP_API_KEY", "")
    if not key:
        return {"mode": "auth_error", "detail": "LLAMA_SWAP_API_KEY fehlt"}
    req = request.Request(
        URL, headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
        method="GET"
    )
    try:
        with request.urlopen(req, timeout=2) as response:
            queue = json.load(response)
        running = queue.get("queue_running") if isinstance(queue, dict) else None
        pending = queue.get("queue_pending") if isinstance(queue, dict) else None
        if not isinstance(running, list) or not isinstance(pending, list):
            return {"mode": "proxy_unknown", "detail": "Unbekanntes Queue-Format"}
        job = ""
        if running and isinstance(running[0], list) and len(running[0]) > 1:
            job = str(running[0][1])[:12]
        return {"mode": "comfy", "port": 8081, "running": len(running),
                "pending": len(pending), "job": job}
    except error.HTTPError as exc:
        if exc.code in (401, 403):
            return {"mode": "auth_error", "detail": "HTTP %d: Authentifizierung verweigert" % exc.code}
        body = exc.read(128).decode("utf-8", "replace").strip()
        if exc.code == 503:
            if "inactive" in body.lower():
                return {"mode": "comfy_inactive"}
            return {"mode": "comfy_switching", "detail": body[:80] or "GPU busy"}
        return {"mode": "proxy_unknown", "detail": "HTTP %d" % exc.code}
    except (OSError, ValueError, TypeError) as exc:
        return {"mode": "proxy_unreachable", "detail": type(exc).__name__}

def publish(status):
    DEST.parent.mkdir(parents=True, exist_ok=True)
    status["sampled_at"] = time.time()
    descriptor, path = tempfile.mkstemp(dir=str(DEST.parent), prefix="status.tmp.")
    try:
        os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(status, output, separators=(",", ":"))
            output.write("\n")
        os.replace(path, DEST)
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass

def main():
    while True:
        started = time.monotonic()
        publish(probe())
        time.sleep(max(0.25, 2.0 - (time.monotonic() - started)))

if __name__ == "__main__":
    main()
