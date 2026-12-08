#!/usr/bin/env bash
# Installs the auto-book watcher: a local venv with Playwright + Firefox, and a
# systemd *user* timer running autobook.py every minute. Run setup.sh first.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
UNIT_DIR="$HOME/.config/systemd/user"
PY="$DIR/.venv/bin/python"

[[ -f "$DIR/config.json" ]] || { echo "Run ./setup.sh first (creates config.json)"; exit 1; }

if [[ ! -x "$PY" ]]; then
  python3 -m venv "$DIR/.venv"
fi
"$PY" -m pip install -q -r "$DIR/requirements.txt"
"$PY" -m playwright install firefox

# Copy the autobook block into config.json if missing (stays disabled until you enable it).
"$PY" - "$DIR/config.example.json" "$DIR/config.json" <<'PY'
import json, sys
example, path = sys.argv[1:]
cfg = json.load(open(path))
if "autobook" not in cfg:
    cfg["autobook"] = json.load(open(example))["autobook"]
    json.dump(cfg, open(path, "w"), indent=2)
    print("Added disabled 'autobook' block to config.json")
PY

# The checkout browser is a visible window: pin this desktop session's display
# into the unit so it still works after a reboot (re-run setup if your display changes).
mkdir -p "$UNIT_DIR"
cat > "$UNIT_DIR/ticket-autobook.service" <<UNIT
[Unit]
Description=Cricket ticket auto-book watcher (stops at payment)

[Service]
Type=oneshot
WorkingDirectory=$DIR
Environment="DISPLAY=${DISPLAY:-:0}"
Environment="WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-}"
Environment="XAUTHORITY=${XAUTHORITY:-$HOME/.Xauthority}"
ExecStart="$PY" "$DIR/autobook.py"
# must exceed MAX_QUEUE_HOURS (10) + hold so Firefox is never killed mid-queue/payment
TimeoutStartSec=11h
UNIT

cat > "$UNIT_DIR/ticket-autobook.timer" <<UNIT
[Unit]
Description=Run ticket auto-book watcher every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=5s

[Install]
WantedBy=timers.target
UNIT

systemctl --user daemon-reload
systemctl --user enable --now ticket-autobook.timer
cat <<MSG
Auto-book timer active (does nothing until autobook.enabled=true).
Next:
  1. $PY $DIR/autobook.py --login          # log in to District once, close window
  2. $PY $DIR/autobook.py --probe "B Stand" # dry run, check the screenshots in autobook-shots/
  3. set "enabled": true under "autobook" in config.json
MSG
