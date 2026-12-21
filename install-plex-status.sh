#!/usr/bin/env bash
set -euo pipefail
[[ "$EUID" -eq 0 ]] || { echo "Als root ausführen." >&2; exit 1; }
cd "$(dirname "$0")"
python3 - <<'PY'
import ast
from pathlib import Path
name="augustus-plex-status-export.py"
ast.parse(Path(name).read_text(),filename=name)
PY
install -m 0755 augustus-plex-status-export.py /usr/local/bin/augustus-plex-status-export.py
install -m 0644 augustus-plex-status-export.service /etc/systemd/system/augustus-plex-status-export.service
systemctl daemon-reload
systemctl enable --now augustus-plex-status-export.service
systemctl restart augustus-plex-status-export.service
echo "Statusdienst auf plex installiert."
echo "Prüfen: systemctl status augustus-plex-status-export.service"
echo "Ausgabe: cat /run/augustus-ki/status.json"
