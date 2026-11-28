#!/usr/bin/env bash
# ==============================================================================
# Autonomous LinkedIn Agent Runner
# Automatically executes using the project's virtualenv Python interpreter.
#
# Examples:
#   ./run.sh --dry-run
#   ./run.sh
#   ./run.sh --topic "React 19 Actions"
#   ./run.sh --listen
# ==============================================================================
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"

if [ ! -f "$PYTHON_BIN" ]; then
    echo "❌ Virtual environment not found at $PYTHON_BIN"
    echo "Run: python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt"
    exit 1
fi

# Skip LinkedIn auth/cookie preflight for modes that never publish
SKIP_PREFLIGHT=0
for arg in "$@"; do
    case "$arg" in
        --dry-run|--setup-bot|--help|-h)
            SKIP_PREFLIGHT=1
            break
            ;;
    esac
done

if [ "$SKIP_PREFLIGHT" -eq 0 ]; then
    # Verify LinkedIn API token & Groups cookie BEFORE generating content or infographics
    "$PYTHON_BIN" "$PROJECT_DIR/ensure_token.py"
fi

exec "$PYTHON_BIN" "$PROJECT_DIR/agent.py" "$@"
