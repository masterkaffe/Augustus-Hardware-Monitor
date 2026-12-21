# Augustus Hardware Monitor

A lightweight Bash terminal dashboard for the **Augustus** Proxmox/Linux host.

It combines local hardware telemetry with selected OpenWrt sensor and network data in one live view:

- AMD Threadripper CPU temperatures and CCDs
- DDR4 DIMM temperature sensors
- Intel Arc GPU temperature
- NVMe temperatures
- Physical disk I/O utilization bars
- ASRock TRX40 Creator / NCT6683 mainboard sensors
- Fan and water-pump RPM
- Mellanox and Aquantia temperatures from OpenWrt over SSH
- Live OpenWrt RX/TX traffic with adaptive bit/s, Kbit/s, Mbit/s and Gbit/s units

## Hardware profile

This repository is currently tailored to the Augustus host:

- ASRock TRX40 Creator
- AMD Threadripper 3960X
- Intel Arc A770
- Nuvoton NCT6683 hardware monitor
- Intel Optane + Samsung 970 EVO Plus NVMe devices
- OpenWrt router at `192.168.10.2`
- Mellanox ConnectX interfaces and Aquantia 10G interface on OpenWrt

The script can be adapted to other systems, but sensor names, PCI addresses and interface names may need adjustment.

## Fan mapping

| Fan | Label | Function |
|---|---|---|
| FAN1 | CPU Fan | CPU/radiator fan, controlled from CPU temperature |
| FAN2 | VRM Fan | MOSFET/VRM fan on the mainboard |
| FAN3 | Water Pump | CPU water-cooling pump |
| FAN4 | Top / RAM Fan | Upper case fan for RAM/mainboard airflow |
| FAN5 | NVMe Fan | Lower case fan for NVMe/PCIe airflow |
| FAN6 | HDD Fan | External HDD fan; currently without a usable tachometer signal |

## Requirements

On the Proxmox/Linux host:

```bash
apt install lm-sensors openssh-client
```

The NCT6683 chip on the ASRock TRX40 Creator requires:

```text
options nct6683 force=1
```

in:

```text
/etc/modprobe.d/nct6683.conf
```

On OpenWrt the script expects `ethtool`, hwmon support and SSH key authentication from Augustus.

## Installation und gleichzeitige Anzeige

Der Monitor besteht aus drei Teilen:

1. `augustus-temp-collect` sammelt die Werte lokal auf `augustus`, inklusive SSH-Zugriff auf OpenWrt und die aktive GPU-VM.
2. `augustus-temp-collector.timer` ruft den Collector regelmässig auf. Der systemd-Service hat ein festes Zeitlimit; ein hängender SSH-Prozess darf den Monitor nicht dauerhaft blockieren.
3. `augustus-temp` zeigt ausschliesslich die letzte vollständige Momentaufnahme aus `/run/augustus-temp/snapshot` an, ohne selbst Hardware oder SSH abzufragen.

Installation auf `augustus` als root:

```bash
git clone https://github.com/masterkaffe/Augustus-Hardware-Monitor.git
cd Augustus-Hardware-Monitor
./install.sh
```

Bei bestehender Installation genügt `git pull && ./install.sh`, wenn keine lokalen Änderungen einen Konflikt verursachen.

Einmalige Anzeige:

```bash
augustus-temp
```

**Empfohlene Live-Anzeige (automatisches Ende nach 24 Stunden):**

```bash
augustus-watch
```

`augustus-watch` prüft nur alle 1 Sekunde den Zeitstempel der Snapshot-Datei und zeichnet das Terminal **erst bei neuen Messwerten** neu. Es ruft weder GPU noch OpenWrt ab. Bei fehlenden oder veralteten Messwerten bleibt die letzte vollständige Anzeige sichtbar; der Warnhinweis wird bei Erreichen der Altersgrenze aktualisiert. Der Collector läuft unabhängig weiter. Optional lässt sich das Polling mit `AUGUSTUS_WATCH_POLL=2 augustus-watch` anpassen.

Herkömmliches `watch -c -n2 augustus-temp` bleibt verfügbar, läuft aber ohne Zeitlimit und zeichnet auch unveränderte Werte neu. Die Option `AUGUSTUS_MAX_AGE=45` steuert die Warnschwelle für veraltete Momentaufnahmen.

Mehrere Terminals können gleichzeitig zugreifen, auch über SSH aus anderen VMs:

```bash
ssh root@augustus augustus-temp
```

(Der SSH-Zugang muss bereits eingerichtet sein; Hostnamen/IP-Adressen können abweichen.)

Collector-Zustand und Fehler:

```bash
systemctl status augustus-temp-collector.timer
systemctl status augustus-temp-collector.service
journalctl -u augustus-temp-collector.service -n 40 --no-pager
```

Der Collector wird nach Abschluss seiner Messung erneut geplant; bei SSH-Problemen kann ein Messzyklus länger dauern. Der letzte gültige Snapshot bleibt sichtbar und wird bei Überschreitung des Alterslimits als veraltet gekennzeichnet. Die Snapshot-Datei wird atomar ausgetauscht.


## LLM Live-Token/s (KIPlex / VM 108)

Ein separater systemd-Dienst `augustus-llm-live.service` liest ungefähr einmal pro Sekunde die Metriken des **bereits laufenden** `llama-server` in KIPlex (VM 108). Er verwendet den vorhandenen SSH-Schlüssel und startet weder Modelle noch Anfragen. Die LLM-Daten stehen unter `/run/augustus-temp/llm-live` und werden atomar aktualisiert.

`augustus-watch` aktualisiert die Anzeige, sobald der Hardware-Snapshot **oder** die LLM-Live-Datei erneuert wird. Beliebig viele Konsolen lesen diese Dateien, ohne eigene SSH-Verbindungen zur LLM-VM aufzubauen.

**Generierung (ca. 1 s):** Wird bevorzugt aus `GET /slots` und der Änderung von `next_token.n_decoded` bei derselben aktiven Anfrage berechnet. Das ist eine kurze Intervallmessung, keine mathematisch punktgenaue Instantangeschwindigkeit. Falls Slot-Daten fehlen, dient die Änderung des kumulierten `llamacpp:tokens_predicted_total` als gekennzeichnete Fallback-Schätzung.

**Prompt-Zähler (ca. 1 s):** Wird aus `llamacpp:prompt_tokens_total` berechnet. Je nach llama.cpp-Version werden diese Zähler nicht während der Prompt-Verarbeitung, sondern erst später aktualisiert; deshalb ist die Anzeige **nicht garantiert eine Live-Prefill-Geschwindigkeit**.

`llama-server` benötigt `--metrics`; die Slot-API `/slots` ist normalerweise bereits aktiviert. Ohne aktives Modell oder bei SSH-Ausfall erscheint ein Status statt eines erfundenen Werts.

**ComfyUI über GPU-Queue (authentifiziert):** Keine zusätzliche Installation auf `plex` erforderlich. Der bestehende LLM-Sampler auf `augustus` führt bereits über SSH Python auf `plex` aus. Wenn kein `llama-server` mit nutzbaren Metriken verfügbar ist, liest dieser SSH-Prozess lokal die vom Benutzer `martin` lesbare Datei `/etc/llama-swap/llama-swap.env`, extrahiert `LLAMA_SWAP_API_KEY` und fragt damit lesend `GET http://127.0.0.1:8081/comfyui/queue` mit Bearer-Authentifizierung ab. **Der API-Key wird niemals nach `augustus` übertragen** und erscheint weder in Logs noch der Statusausgabe. Angezeigt werden nur Queue-Zahlen, eine gekürzte Job-ID und Statusmeldungen. Die bestehende `gpu-queue` und `llama-swap` bleiben unverändert. Ein `HTTP 503` steht je nach Antwort für ComfyUI inaktiv oder GPU-Umschaltung. Ein `HTTP 401` wird als Authentifizierungsfehler angezeigt.

**CPU-LLM parallel zur GPU:** Der Monitor erkennt separat einen CPU-only-`llama-server` (z. B. `--device none`) und zeigt dessen Modellnamen und Prozessstatus auch während eines ComfyUI-Renders. Ohne `--metrics` und zugängliche Tokenzähler wird `CPU Token/s` als nicht verfügbar angezeigt, nicht als erfundener Wert. `Sampling` steht bis zur Anbindung sicherer ComfyUI-Progress-Ereignisse auf `–`; die reine Queue-API liefert keine it/s. Vorhandene GPU-LLM-Tokenmessung bleibt erhalten.

**KI LIVE: Kompakte Vier-Zeilen-Anzeige:** Die Statusanzeige passt sich an den aktiven Dienst an: ComfyUI-Rendern hat Vorrang, danach ein laufender llama.cpp-Server (GPU oder CPU), danach der CPU-LLM-Bereitschaftsstatus. Sie zeigt ausschliesslich Status, Modell/Anwendung, Recheneinheit und Geschwindigkeit. Für llama.cpp wird die vorhandene Token/s-Messung verwendet. Die ComfyUI-Queue liefert **keine it/s-Messung**; daher zeigt der Monitor hier ausdrücklich `– it/s (nicht verfügbar)` statt eines erfundenen Werts. Für den CPU-only llama-server ohne `--metrics` bleibt Token/s ebenfalls als nicht verfügbar markiert.

Installieren ausschliesslich auf `augustus`: `git pull --ff-only && sudo ./install.sh`. Ein laufender ComfyUI-Job wird anhand der echten Queue-Zahlen erkannt; prozentualer Fortschritt wird nicht geschätzt. Es wird kein zusätzlicher Dienst auf `plex` gestartet.

Prüfen:

```bash
systemctl status augustus-llm-live.service
cat /run/augustus-temp/llm-live
augustus-watch
```

## OpenWrt SSH

The default OpenWrt target is:

```text
root@192.168.10.2
```

A passwordless SSH key is required for live OpenWrt data:

```bash
ssh -o BatchMode=yes root@192.168.10.2 'echo OK'
```

The command should return `OK` without prompting for a password.

## OpenWrt interface mapping

Current Augustus/OpenWrt mapping:

| Interface | Role | Link |
|---|---|---:|
| eth3 | WAN / Init7 | 25 Gbit/s |
| eth4 | Mellanox LAN | 10 Gbit/s |
| eth5 | Realtek LAN | 1 Gbit/s |
| eth6 | Aquantia 10G | shown as DOWN when no link is present |

## Color thresholds

Temperature thresholds depend on each sensor section.

Disk I/O and network utilization bars use:

- **0–59 %**: green
- **60–84 %**: yellow
- **85–100 %**: red

A red I/O bar means high utilization, not necessarily a hardware fault.

## Notes

Kurzlebiger Zählerzustand, Cache und Locks liegen unter `/run/augustus-temp/`. Der Collector verarbeitet jeweils einen Messzyklus, während beliebig viele Anzeigeprozesse den Cache lesen. Die GPU-Messung nutzt `intel_gpu_top` für Engines und `nvtop -s` für VRAM, sofern verfügbar.

## License

No license has been selected yet. Add an explicit license before treating the project as reusable third-party software.
