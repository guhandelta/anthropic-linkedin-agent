#!/usr/bin/env bash
# ==============================================================================
# Native macOS LaunchAgent: Daily LI_AT Cookie Sync to GitHub Actions Secrets
# ==============================================================================
# Silently checks Playwright's `browser_profile/` every day and uploads the active
# `li_at` cookie (plus verified LINKEDIN_ACCESS_TOKEN) to GitHub Secrets via `gh`.
# If `browser_profile/` ever expires, sends a Telegram alert asking you to sign in once.
#
# Usage:
#   ./setup_mac_li_at_sync.sh         (Defaults to 08:30 AM local time every day)
#   ./setup_mac_li_at_sync.sh 9 0     (Runs at 09:00 AM local time every day)
# ==============================================================================
set -e

echo "⛔ Retired: sending your LinkedIn cookie to GitHub makes LinkedIn log you out everywhere."
echo "   Group posts now run on this Mac instead. Run: ./setup_mac_group_poster.sh"
exit 1

PLIST_NAME="com.guha.linkedin-li-at-sync.plist"
PLIST_PATH="$HOME/Library/LaunchAgents/$PLIST_NAME"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"

HOUR=${1:-8}
MINUTE=${2:-30}

echo "Configuring daily LI_AT -> GitHub Secrets sync for $HOUR:$(printf "%02d" $MINUTE)..."
mkdir -p "$HOME/Library/LaunchAgents"

cat <<EOF > "$PLIST_PATH"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.guha.linkedin-li-at-sync</string>

    <key>ProgramArguments</key>
    <array>
        <string>$PYTHON_BIN</string>
        <string>$PROJECT_DIR/scripts/sync_li_at.py</string>
        <string>--no-login</string>
        <string>--include-token</string>
    </array>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
    </dict>

    <key>WorkingDirectory</key>
    <string>$PROJECT_DIR</string>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>$HOUR</integer>
        <key>Minute</key>
        <integer>$MINUTE</integer>
    </dict>

    <key>StandardOutPath</key>
    <string>$PROJECT_DIR/li_at_sync.log</string>
    <key>StandardErrorPath</key>
    <string>$PROJECT_DIR/li_at_sync.log</string>
</dict>
</plist>
EOF

launchctl unload "$PLIST_PATH" 2>/dev/null || true
launchctl load "$PLIST_PATH"

echo "✅ Installed daily LI_AT sync LaunchAgent at $PLIST_PATH"
echo "Logs will be written to: $PROJECT_DIR/li_at_sync.log"
