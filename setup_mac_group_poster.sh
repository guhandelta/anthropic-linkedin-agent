#!/usr/bin/env bash
# ==============================================================================
# Native macOS LaunchAgent: post GitHub's queued LinkedIn group posts from this Mac
# ==============================================================================
# GitHub posts to your wall and leaves a note in state/group_queue/. This background job
# checks for new notes every 10 minutes (and right after login or wake) and posts them to
# your LinkedIn groups with this Mac's own signed-in browser_profile/. The li_at cookie
# never leaves the Mac, so LinkedIn has no reason to cancel it.
#
# It also switches off the old daily LI_AT -> GitHub sync (com.guha.linkedin-li-at-sync),
# because sending the cookie to GitHub is what made LinkedIn log you out.
#
# Usage:
#   ./setup_mac_group_poster.sh          (check every 10 minutes)
#   ./setup_mac_group_poster.sh 300      (check every 5 minutes)
# Remove:
#   launchctl bootout gui/$(id -u)/com.guha.linkedin-group-poster
#   rm ~/Library/LaunchAgents/com.guha.linkedin-group-poster.plist
# ==============================================================================
set -e

LABEL="com.guha.linkedin-group-poster"
PLIST_PATH="$HOME/Library/LaunchAgents/$LABEL.plist"
OLD_LABEL="com.guha.linkedin-li-at-sync"
OLD_PLIST="$HOME/Library/LaunchAgents/$OLD_LABEL.plist"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
INTERVAL=${1:-600}

if [ ! -x "$PYTHON_BIN" ]; then
  echo "❌ $PYTHON_BIN not found. Create the virtualenv first (python3 -m venv .venv && .venv/bin/pip install -r requirements.txt)."
  exit 1
fi

# 1. Retire the old cookie upload to GitHub
if [ -f "$OLD_PLIST" ]; then
  launchctl bootout "gui/$(id -u)/$OLD_LABEL" 2>/dev/null || launchctl unload "$OLD_PLIST" 2>/dev/null || true
  mv "$OLD_PLIST" "$OLD_PLIST.disabled"
  echo "✅ Turned off the old daily LI_AT upload to GitHub (kept as $OLD_PLIST.disabled)."
fi

# 2. Install the group poster
mkdir -p "$HOME/Library/LaunchAgents"
cat <<EOF > "$PLIST_PATH"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>

    <key>ProgramArguments</key>
    <array>
        <string>$PYTHON_BIN</string>
        <string>$PROJECT_DIR/scripts/post_group_queue.py</string>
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

    <!-- Run at login, then every INTERVAL seconds. launchd also runs a missed interval on wake. -->
    <key>RunAtLoad</key>
    <true/>
    <key>StartInterval</key>
    <integer>$INTERVAL</integer>

    <key>StandardOutPath</key>
    <string>$PROJECT_DIR/group_poster.log</string>
    <key>StandardErrorPath</key>
    <string>$PROJECT_DIR/group_poster.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"

echo "✅ Installed $LABEL (checks every $((INTERVAL / 60)) minutes and on wake)."
echo "   Log: $PROJECT_DIR/group_poster.log"
echo "   Check it any time: ./.venv/bin/python scripts/post_group_queue.py --check"
