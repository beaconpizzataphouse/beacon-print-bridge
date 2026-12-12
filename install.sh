#!/usr/bin/env bash
# Install the Beacon print bridge on Raspberry Pi OS.
# Run from this folder on the Pi:  sudo ./install.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run with sudo:  sudo ./install.sh" >&2
  exit 1
fi

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR=/opt/beacon-print-bridge
CONFIG_DIR=/etc/beacon-print-bridge
STATE_DIR=/var/lib/beacon-print-bridge

if ! id beacon-bridge >/dev/null 2>&1; then
  useradd --system --home-dir "$STATE_DIR" --shell /usr/sbin/nologin beacon-bridge
fi

install -d -m 0755 "$APP_DIR" "$CONFIG_DIR"
install -d -m 0750 -o beacon-bridge -g beacon-bridge "$STATE_DIR"
install -m 0644 "$SRC_DIR/bridge.py" "$APP_DIR/bridge.py"
install -m 0644 "$SRC_DIR/logo_bitmap.py" "$APP_DIR/logo_bitmap.py"
install -m 0644 "$SRC_DIR/font_bitmap.py" "$APP_DIR/font_bitmap.py"

if [ -f "$CONFIG_DIR/config.json" ]; then
  echo "Keeping existing $CONFIG_DIR/config.json"
else
  install -m 0644 "$SRC_DIR/config.example.json" "$CONFIG_DIR/config.json"
  echo "Installed default config: $CONFIG_DIR/config.json"
fi

install -m 0644 "$SRC_DIR/beacon-print-bridge.service" \
  /etc/systemd/system/beacon-print-bridge.service
systemctl daemon-reload
systemctl enable beacon-print-bridge.service
systemctl restart beacon-print-bridge.service

echo
echo "Beacon print bridge is installed and running."
echo "First startup records existing orders as a baseline and prints nothing."
echo "Check it with:  systemctl status beacon-print-bridge --no-pager"
echo "Watch logs:     journalctl -u beacon-print-bridge -f"
echo "Test printers:  python3 $APP_DIR/bridge.py --check-printers"
echo "Test page:      python3 $APP_DIR/bridge.py --test-print all"
