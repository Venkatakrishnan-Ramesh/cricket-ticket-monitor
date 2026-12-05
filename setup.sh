#!/usr/bin/env bash
# Creates config.json from config.example.json with a private random ntfy topic,
# then installs a systemd *user* timer that runs monitor.py every 2 minutes.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
CONFIG="$DIR/config.json"
UNIT_DIR="$HOME/.config/systemd/user"

if [[ ! -f "$CONFIG" ]]; then
  TOPIC="tix-$(python3 -c 'import secrets;print(secrets.token_hex(8))')"
  python3 - "$DIR/config.example.json" "$CONFIG" "$TOPIC" <<'PY'
import json, sys
src, dst, topic = sys.argv[1:]
cfg = json.load(open(src))
cfg["ntfy_topic"] = topic
json.dump(cfg, open(dst, "w"), indent=2)
PY
  chmod 600 "$CONFIG"
  echo "Created $CONFIG"
fi

mkdir -p "$UNIT_DIR"
cat > "$UNIT_DIR/ticket-monitor.service" <<UNIT
[Unit]
Description=Cricket ticket release monitor
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 $DIR/monitor.py
TimeoutStartSec=100
UNIT

cat > "$UNIT_DIR/ticket-monitor.timer" <<UNIT
[Unit]
Description=Run ticket monitor every 2 minutes

[Timer]
OnBootSec=1min
OnUnitActiveSec=2min
AccuracySec=15s
Persistent=true

[Install]
WantedBy=timers.target
UNIT

systemctl --user daemon-reload
systemctl --user enable --now ticket-monitor.timer
echo "Timer active. Subscribe to this ntfy topic on your phone (keep it private):"
python3 -c "import json;print(json.load(open('$CONFIG'))['ntfy_topic'])"
