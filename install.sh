#!/usr/bin/env bash
# Install or update aws-monitor on Ubuntu or Amazon Linux 2023.
# Usage: sudo bash install.sh
set -euo pipefail

APP_DIR=/opt/aws-monitor
ENV_FILE=/etc/aws-monitor.env
UNIT=/etc/systemd/system/aws-monitor.service

[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo bash install.sh" >&2; exit 1; }
cd "$(dirname "$0")"
for f in monitor.py requirements.txt env.example; do
  [ -f "$f" ] || { echo "Missing file: $f" >&2; exit 1; }
done

if command -v apt-get >/dev/null; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y python3 python3-venv
elif command -v dnf >/dev/null; then
  dnf install -y python3
else
  echo "Unsupported system: apt-get or dnf is required" >&2
  exit 1
fi

id aws-monitor &>/dev/null || useradd --system --no-create-home --shell /usr/sbin/nologin aws-monitor

install -d -m 755 "$APP_DIR"
install -m 644 monitor.py requirements.txt "$APP_DIR/"
[ -x "$APP_DIR/venv/bin/pip" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --upgrade -r "$APP_DIR/requirements.txt"

# Existing settings are kept on update
[ -f "$ENV_FILE" ] || install -m 600 env.example "$ENV_FILE"
chmod 600 "$ENV_FILE"

cat > "$UNIT" <<'UNIT_EOF'
[Unit]
Description=AWS monitor with Telegram alerts
After=network-online.target
Wants=network-online.target

[Service]
User=aws-monitor
EnvironmentFile=/etc/aws-monitor.env
ExecStart=/opt/aws-monitor/venv/bin/python /opt/aws-monitor/monitor.py
StateDirectory=aws-monitor
Restart=always
RestartSec=30
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only

[Install]
WantedBy=multi-user.target
UNIT_EOF

systemctl daemon-reload
systemctl enable aws-monitor

if grep -Eq '^TELEGRAM_BOT_TOKEN=.+' "$ENV_FILE" && grep -Eq '^TELEGRAM_CHAT_ID=.+' "$ENV_FILE"; then
  systemctl restart aws-monitor
  sleep 3
  systemctl is-active --quiet aws-monitor || { echo "Service failed, see: journalctl -u aws-monitor -n 30" >&2; exit 1; }
  echo "aws-monitor is running"
else
  echo "Fill in $ENV_FILE, then run: sudo systemctl restart aws-monitor"
fi
