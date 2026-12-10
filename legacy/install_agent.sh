#!/usr/bin/env bash
set -e

USER_NAME="vboxuser"
AGENT_DIR="/opt/orca-agent"
AGENT_FILE="$AGENT_DIR/agent.py"

sudo apt update
sudo apt install -y python3-flask python3-psutil stress apache2-utils

# directorio del agente
sudo mkdir -p "$AGENT_DIR"
sudo chown -R "$USER_NAME":"$USER_NAME" "$AGENT_DIR"

# mueve agent.py si está en /tmp
if [ -f /tmp/agent.py ]; then
  sudo mv /tmp/agent.py "$AGENT_FILE"
fi

sudo chmod +x "$AGENT_FILE"
sudo chown "$USER_NAME":"$USER_NAME" "$AGENT_FILE"

# systemd service
sudo tee /etc/systemd/system/orca-agent.service >/dev/null <<EOF
[Unit]
Description=ORCA Test Agent
After=network.target

[Service]
ExecStart=/usr/bin/python3 $AGENT_FILE
Restart=always
RestartSec=2
User=$USER_NAME

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable orca-agent
sudo systemctl restart orca-agent

echo "== STATUS =="
sudo systemctl status orca-agent --no-pager
