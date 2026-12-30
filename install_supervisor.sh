#!/usr/bin/env bash
# Install/refresh the TradeKing supervisor systemd service.
# Run after a cloud VM replacement (unit + proxy env live outside ~).
set -euo pipefail
cd /home/hatch/workspace/tradeking-cloud
# Proxy env the engine needs for Angel/Yahoo/Telegram egress.
env | grep -iE '^(https?_proxy|all_proxy|no_proxy)=' > /etc/tradeking-proxy.env
chmod 600 /etc/tradeking-proxy.env
cat > /etc/systemd/system/tradeking-supervisor.service <<'EOF'
[Unit]
Description=TradeKing cloud engine supervisor
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/hatch/workspace/tradeking-cloud
EnvironmentFile=/etc/tradeking-proxy.env
ExecStart=/home/hatch/workspace/tradeking-cloud/.venv/bin/python /home/hatch/workspace/tradeking-cloud/supervisor.py
Restart=always
RestartSec=5
StandardOutput=append:/home/hatch/workspace/tradeking-cloud/logs/supervisor.log
StandardError=append:/home/hatch/workspace/tradeking-cloud/logs/supervisor.log

[Install]
WantedBy=default.target
EOF
cp /etc/systemd/system/tradeking-supervisor.service \
   /home/hatch/workspace/tradeking-cloud/tradeking-supervisor.service
systemctl daemon-reload
systemctl enable tradeking-supervisor >/dev/null 2>&1 || true
systemctl restart tradeking-supervisor
sleep 3
systemctl is-active tradeking-supervisor
