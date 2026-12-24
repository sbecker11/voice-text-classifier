#!/bin/zsh
# Install (or re-install) the Messages forwarder as a LaunchAgent on this Mac:
# every 2 minutes it emails new texts from Messages to scbboston@gmail.com for
# the voice-text classifier. Safe to run again; it replaces the old agent.
#
#   ./mac/install.sh            # install and start
#   ./mac/install.sh --remove   # stop and remove
set -euo pipefail

LABEL="com.sbecker11.voice-text-classifier.messages-forwarder"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
SCRIPT="$(cd "$(dirname "$0")" && pwd)/forward_messages.py"
LOG_DIR="$HOME/Library/Logs/voice-text-classifier"
DOMAIN="gui/$(id -u)"

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
if [[ "${1:-}" == "--remove" ]]; then
  rm -f "$PLIST"
  echo "Removed $LABEL."
  exit 0
fi

PY="$(command -v python3)"
PY_REAL="$("$PY" -c 'import os, sys; print(os.path.realpath(sys.executable))')"
PY_APP="$("$PY" -c 'import os, sys; p = os.path.join(sys.base_prefix, "Resources", "Python.app"); print(p if os.path.isdir(p) else os.path.realpath(sys.executable))')"
mkdir -p "$LOG_DIR" "$(dirname "$PLIST")"

cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY_REAL</string>
    <string>$SCRIPT</string>
  </array>
  <key>StartInterval</key>
  <integer>120</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$LOG_DIR/messages-forwarder.log</string>
  <key>StandardErrorPath</key>
  <string>$LOG_DIR/messages-forwarder.log</string>
</dict>
</plist>
EOF

launchctl bootstrap "$DOMAIN" "$PLIST"
cat <<EOF
Installed $LABEL (runs every 2 minutes).

One-time permissions, if not already given:
  1. Full Disk Access (to read Messages):
     System Settings → Privacy & Security → Full Disk Access → + →
     Command+Shift+G → $PY_APP
  2. A Google app password for the sending account
     (https://myaccount.google.com/apppasswords), saved as the only line of
     ~/.config/voice-text-classifier/smtp-app-password, then: chmod 600 that file.

Log: $LOG_DIR/messages-forwarder.log
Run now: launchctl kickstart -k $DOMAIN/$LABEL
EOF
