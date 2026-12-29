"""ensure_token.py — Preflight LinkedIn API token & Groups cookie validator.

Runs BEFORE the agent generates post content or infographics so you never waste
LLM calls or wait through editorial review only to fail on auth at publish time.

Checks performed:
  1. LinkedIn OAuth 2.0 access token (LINKEDIN_ACCESS_TOKEN) via live /v2/userinfo probe.
     - If missing/expired on a local Mac with GUI, launches `linkedin_auth.py` to refresh,
       records `LINKEDIN_TOKEN_EXPIRES_AT` in `.env`, and re-verifies.
     - On headless/CI/LaunchAgent runs, fails fast and sends a Telegram alert.
     - On transient network errors, retries with backoff and falls back safely.
  2. LinkedIn Groups Playwright session (`browser_profile/` or `LI_AT` cookie) when
     `POST_TO_GROUPS` is enabled and `config.yaml` lists target groups.
     - Verifies both signed-in feed and the first target group's "Start a post" box
       without posting anything.
     - On a local interactive terminal, launches `linkedin_groups.py --login` to refresh
       the session and re-verifies.
     - On headless/LaunchAgent runs, alerts Telegram and continues wall-only (a broken
       group session never stops the wall post unless `REQUIRE_GROUPS=1`).
     - Skipped entirely when `GROUPS_VIA_MAC=1` (GitHub runs hand group posts to the Mac).
"""

from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import requests
import yaml
from dotenv import dotenv_values, load_dotenv, set_key

PROJECT_ROOT = Path(__file__).parent
ENV_PATH = PROJECT_ROOT / ".env"
CONFIG_PATH = PROJECT_ROOT / "config.yaml"

TOKEN_KEY = "LINKEDIN_ACCESS_TOKEN"
EXPIRES_KEY = "LINKEDIN_TOKEN_EXPIRES_AT"
USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
OAUTH_PORT = 8765
EXPIRY_WARN_DAYS = 5
EXPIRY_SAFETY_MARGIN_S = 12 * 3600


def _is_truthy(val: str | None) -> bool:
    return (val or "").strip().lower() in ("1", "true", "yes", "on")


def _is_falsy(val: str | None) -> bool:
    return (val or "").strip().lower() in ("0", "false", "no", "off")


def can_use_interactive_browser(require_tty: bool = False, no_refresh: bool = False) -> bool:
    """Return True only when an interactive browser login can safely run."""
    if no_refresh or _is_truthy(os.getenv("NO_BROWSER")) or _is_truthy(os.getenv("CI")):
        return False
    if os.getenv("GITHUB_ACTIONS"):
        return False
    if require_tty and not (sys.stdin and sys.stdin.isatty()):
        return False
    return True


def is_port_free(host: str = "127.0.0.1", port: int = OAUTH_PORT) -> bool:
    """Check whether the local OAuth callback port is free before launching linkedin_auth.py."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def notify_telegram(text: str, disable_web_page_preview: bool = True) -> None:
    """Best-effort Telegram alert so headless/scheduled failures are visible immediately."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not bot_token or not chat_id:
        return
    data = {"chat_id": chat_id, "text": text}
    if disable_web_page_preview:
        data["disable_web_page_preview"] = "true"
    try:
        requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendMessage",
            data=data,
            timeout=10,
        )
    except Exception:
        pass


def verify_linkedin_token(token: str | None, retries: int = 2, timeout: int = 15) -> tuple[str, str]:
    """Validate LINKEDIN_ACCESS_TOKEN live against LinkedIn's /v2/userinfo endpoint.

    Returns (status, detail) where status is one of:
      - "ok": token is accepted by LinkedIn right now
      - "missing": token is empty / unset
      - "expired": LinkedIn rejected the token (401/403)
      - "network_error": transient network/5xx error after retries
    """
    if not token or not token.strip():
        return "missing", "LINKEDIN_ACCESS_TOKEN is not set."

    last_err = ""
    for attempt in range(retries + 1):
        try:
            resp = requests.get(
                USERINFO_URL,
                headers={"Authorization": f"Bearer {token.strip()}"},
                timeout=timeout,
            )
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    who = data.get("name") or data.get("sub") or "authenticated member"
                except Exception:
                    who = "authenticated member"
                return "ok", str(who)
            if resp.status_code in (401, 403):
                return "expired", f"LinkedIn rejected token (HTTP {resp.status_code})."
            if resp.status_code >= 500:
                last_err = f"LinkedIn server returned HTTP {resp.status_code}"
            else:
                return "expired", f"Unexpected HTTP {resp.status_code} from LinkedIn userinfo."
        except requests.RequestException as exc:
            last_err = str(exc)

        if attempt < retries:
            time.sleep(attempt + 1)

    return "network_error", last_err or "Could not reach LinkedIn."


def record_expiry(days: int) -> None:
    """Persist an approximate expiry Unix timestamp to .env."""
    if days <= 0:
        return
    expires_ts = int(time.time() + days * 86400)
    ENV_PATH.touch(exist_ok=True)
    set_key(str(ENV_PATH), EXPIRES_KEY, str(expires_ts))


def check_expiry_warning() -> str | None:
    """Return a friendly warning if stored expiry is within EXPIRY_WARN_DAYS, else None."""
    raw = os.getenv(EXPIRES_KEY)
    if not raw:
        return None
    try:
        remaining_s = int(raw) - time.time()
    except ValueError:
        return None
    remaining_days = remaining_s / 86400
    if remaining_days <= EXPIRY_WARN_DAYS:
        return f"LinkedIn OAuth token expires in ~{max(0, int(remaining_days))} day(s)."
    return None


# Shown on Telegram every time the token is about to expire or has expired: what to type, and why.
RENEW_STEPS = (
    "How to renew (about 1 minute). In Terminal on your Mac, run these one at a time:\n\n"
    "1. cd ~/Projects/\"Anthropic LinkedIn Agent\"\n"
    "   Goes to the agent's folder.\n\n"
    "2. git pull\n"
    "   Downloads the latest agent code from GitHub (safe to run any time).\n\n"
    "3. ./.venv/bin/python scripts/renew_linkedin_token.py\n"
    "   Opens LinkedIn in your browser: sign in and click Allow. It saves the new token on your Mac, "
    "copies it to GitHub, and records the new expiry date (60 days) so you get the next reminder.\n\n"
    "Then tap 🚀 Run Daily Post in Telegram."
)


def expiry_reminder() -> str | None:
    """The Telegram reminder to send when the token expires within EXPIRY_WARN_DAYS, else None."""
    if not check_expiry_warning():
        return None
    expires_at = int(os.getenv(EXPIRES_KEY, "0"))
    days = max(0, int((expires_at - time.time()) // 86400))
    when = time.strftime("%d %b %Y", time.gmtime(expires_at))
    left = "less than a day" if days == 0 else f"{days} day{'s' if days != 1 else ''}"
    return (f"⏰ Your LinkedIn posting token expires on {when} (in {left}). "
            "After that, posts stop until you renew it.\n\n" + RENEW_STEPS)


def _python_interpreter() -> str:
    venv = os.getenv("VIRTUAL_ENV")
    if venv:
        candidate = Path(venv) / "bin" / "python"
        if candidate.exists():
            return str(candidate)
    local_venv = PROJECT_ROOT / ".venv" / "bin" / "python"
    if local_venv.exists():
        return str(local_venv)
    return sys.executable


def run_oauth_refresh(timeout_seconds: int | None = None) -> bool:
    """Run linkedin_auth.py interactively, streaming output so the user sees the OAuth URL."""
    if not os.getenv("LINKEDIN_CLIENT_ID") or not os.getenv("LINKEDIN_CLIENT_SECRET"):
        print("❌ Cannot auto-refresh token: LINKEDIN_CLIENT_ID or LINKEDIN_CLIENT_SECRET missing.")
        return False

    if not is_port_free("127.0.0.1", OAUTH_PORT):
        print(
            f"❌ Port {OAUTH_PORT} is already in use, so linkedin_auth.py cannot receive the OAuth callback.\n"
            f"   Close any older linkedin_auth.py process (e.g. `lsof -i :{OAUTH_PORT}`) and retry."
        )
        return False

    if timeout_seconds is None:
        try:
            timeout_seconds = int(os.getenv("OAUTH_TIMEOUT_SECONDS", "180"))
        except ValueError:
            timeout_seconds = 180

    interpreter = _python_interpreter()
    try:
        res = subprocess.run(
            [interpreter, str(PROJECT_ROOT / "linkedin_auth.py")],
            cwd=PROJECT_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"❌ linkedin_auth.py timed out after {timeout_seconds}s waiting for browser login.")
        return False
    except Exception as exc:
        print(f"❌ Failed to launch linkedin_auth.py: {exc}")
        return False

    if res.stdout:
        sys.stdout.write(res.stdout)
        sys.stdout.flush()

    if res.returncode != 0:
        print(f"❌ linkedin_auth.py exited with code {res.returncode}.")
        return False

    days = 60
    for line in (res.stdout or "").splitlines():
        m = re.search(r"valid for approximately\s+(\d+)\s+days", line, re.IGNORECASE)
        if m:
            days = int(m.group(1))
            break
    record_expiry(days)
    load_dotenv(ENV_PATH, override=True)
    return True


def load_target_groups() -> list[str]:
    """Read linkedin.target_groups from config.yaml safely."""
    if not CONFIG_PATH.exists():
        return []
    try:
        cfg = yaml.safe_load(CONFIG_PATH.read_text()) or {}
        groups = (cfg.get("linkedin") or {}).get("target_groups") or []
        return [str(g).strip() for g in groups if str(g).strip()]
    except Exception as exc:
        print(f"⚠️ Could not parse config.yaml for target_groups: {exc}")
        return []


def check_groups_session(target_groups: list[str]) -> dict:
    """Verify Playwright LinkedIn group session without posting anything."""
    try:
        import linkedin_groups
    except Exception as exc:
        return {
            "ok": False,
            "logged_in": False,
            "post_box": False,
            "detail": f"Could not import linkedin_groups / Playwright ({exc}). Run: ./.venv/bin/playwright install chromium",
        }
    try:
        return linkedin_groups.check_groups(target_groups, headless=True)
    except Exception as exc:
        return {
            "ok": False,
            "logged_in": False,
            "post_box": False,
            "detail": f"Browser check failed: {exc}",
        }


def run_groups_login_refresh() -> bool:
    """Launch linkedin_groups.py --login interactively to refresh browser_profile/."""
    interpreter = _python_interpreter()
    try:
        res = subprocess.run(
            [interpreter, str(PROJECT_ROOT / "linkedin_groups.py"), "--login"],
            cwd=PROJECT_ROOT,
            check=False,
        )
        return res.returncode == 0
    except Exception as exc:
        print(f"❌ Failed to launch linkedin_groups.py --login: {exc}")
        return False


RELOADABLE_ENV_KEYS = (
    TOKEN_KEY,
    EXPIRES_KEY,
    "POST_TO_GROUPS",
    "ALLOW_WALL_ONLY_FALLBACK",
    "REQUIRE_GROUPS",
    "LI_AT",
    "LINKEDIN_COOKIE",
)


def refresh_env_from_dotenv() -> None:
    """Reload auth-related keys from .env into os.environ for long-running daemons."""
    if not ENV_PATH.exists():
        return
    values = dotenv_values(ENV_PATH)
    for key in RELOADABLE_ENV_KEYS:
        val = values.get(key)
        if val is not None and val != "":
            os.environ[key] = val


def run_preflight(
    no_refresh: bool = False,
    skip_groups: bool = False,
    allow_wall_only: bool = False,
    reload_env: bool = False,
) -> int:
    """Execute preflight checks for both LinkedIn API token and Groups browser session.

    Exit codes:
      0 — All required auth checks passed (safe to generate post & infographic).
      1 — LinkedIn API token missing/expired and could not be refreshed.
      2 — LinkedIn Groups session invalid and REQUIRE_GROUPS=1 is set.
    """
    load_dotenv(ENV_PATH, override=False)
    if reload_env:
        refresh_env_from_dotenv()

    # ------------------------------------------------------------------
    # 1. Verify LinkedIn OAuth API Token (Personal Wall)
    # ------------------------------------------------------------------
    token = os.getenv(TOKEN_KEY)
    status, detail = verify_linkedin_token(token)

    if status == "ok":
        print(f"✅ LinkedIn API token verified ({detail}).")
        reminder = expiry_reminder()
        if reminder:
            print(reminder)
            notify_telegram(reminder)
    elif status == "network_error":
        print(f"⚠️ Could not reach LinkedIn to verify token ({detail}).")
        if _is_truthy(os.getenv("STRICT_PREFLIGHT")):
            return 1
        # Fallback: check local expiry timestamp if present
        raw_exp = os.getenv(EXPIRES_KEY)
        if raw_exp:
            try:
                if time.time() >= int(raw_exp) - EXPIRY_SAFETY_MARGIN_S:
                    print("❌ Stored LINKEDIN_TOKEN_EXPIRES_AT indicates the token has expired.")
                    return 1
            except ValueError:
                pass
        print("ℹ️ Continuing with existing LINKEDIN_ACCESS_TOKEN (network preflight skipped).")
    else:
        print(f"🔑 LinkedIn API token invalid ({detail}).")
        refreshed = False
        if can_use_interactive_browser(require_tty=True, no_refresh=no_refresh):
            print("🔄 Launching LinkedIn OAuth browser login before generating any content...")
            if run_oauth_refresh():
                status2, detail2 = verify_linkedin_token(os.getenv(TOKEN_KEY))
                if status2 == "ok":
                    print(f"✅ LinkedIn API token refreshed and verified ({detail2}).")
                    refreshed = True
                else:
                    print(f"❌ Token still invalid after OAuth refresh ({detail2}).")
        if not refreshed:
            msg = (
                "⛔ Preflight stopped BEFORE generating your post & infographic: "
                f"LinkedIn API token is invalid ({detail}). LinkedIn tokens expire every 60 days.\n\n"
                + RENEW_STEPS
            )
            print(msg)
            notify_telegram(msg)
            return 1

    # ------------------------------------------------------------------
    # 2. Verify LinkedIn Groups Session (Playwright browser_profile / LI_AT)
    # ------------------------------------------------------------------
    # GROUPS_VIA_MAC: this run (GitHub) only hands group posts to the Mac, so it has no session to check
    groups_disabled = (skip_groups or _is_falsy(os.getenv("POST_TO_GROUPS"))
                       or _is_truthy(os.getenv("GROUPS_VIA_MAC")))
    target_groups = [] if groups_disabled else load_target_groups()

    if groups_disabled:
        print("ℹ️ LinkedIn Groups preflight skipped (POST_TO_GROUPS is off or --skip-groups).")
        return 0
    if not target_groups:
        print("ℹ️ No target_groups configured in config.yaml; skipping Groups preflight.")
        return 0

    print(f"🔍 Checking LinkedIn Groups session ({len(target_groups)} groups configured)...")
    outcome = check_groups_session(target_groups)
    if outcome.get("ok"):
        print(f"✅ LinkedIn Groups session verified: {outcome.get('detail')}")
        return 0

    print(f"⚠️ LinkedIn Groups session check failed: {outcome.get('detail')}")

    # Try interactive login refresh if we have a real interactive terminal + GUI
    if can_use_interactive_browser(require_tty=True, no_refresh=no_refresh):
        print("🔄 Launching `linkedin_groups.py --login` to refresh your browser session before drafting...")
        if run_groups_login_refresh():
            outcome2 = check_groups_session(target_groups)
            if outcome2.get("ok"):
                print(f"✅ LinkedIn Groups session refreshed and verified: {outcome2.get('detail')}")
                return 0
            outcome = outcome2
            print(f"❌ Groups session still failing after login: {outcome.get('detail')}")

    # A broken group session must never stop the wall post: the wall uses the official API token,
    # which works on its own. Only REQUIRE_GROUPS=1 restores the old "stop everything" behaviour.
    strict = _is_truthy(os.getenv("REQUIRE_GROUPS")) and not (
        allow_wall_only or _is_truthy(os.getenv("ALLOW_WALL_ONLY_FALLBACK")))
    fix_hint = "Fix on your Mac: run `./.venv/bin/python linkedin_groups.py --login` and sign in once."
    if not strict:
        warn_msg = (
            "⚠️ LinkedIn Groups session is not working, so this post goes to your wall only (wall-only mode) "
            f"({outcome.get('detail')}).\n{fix_hint}"
        )
        print(warn_msg)
        notify_telegram(warn_msg)
        return 0

    err_msg = (
        "⛔ Preflight stopped BEFORE generating your post & infographic: "
        f"LinkedIn Groups session is not working ({outcome.get('detail')}).\n"
        f"{fix_hint}\n"
        "Or unset REQUIRE_GROUPS to post to your wall only when groups fail."
    )
    print(err_msg)
    notify_telegram(err_msg)
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Preflight check for LinkedIn API token and Groups session.")
    parser.add_argument("--no-refresh", action="store_true", help="Do not launch interactive browser logins.")
    parser.add_argument("--skip-groups", action="store_true", help="Only verify LINKEDIN_ACCESS_TOKEN; skip Playwright group check.")
    parser.add_argument("--allow-wall-only", action="store_true", help="Warn instead of failing if the Groups session is invalid.")
    args = parser.parse_args(argv)
    return run_preflight(
        no_refresh=args.no_refresh,
        skip_groups=args.skip_groups,
        allow_wall_only=args.allow_wall_only,
    )


if __name__ == "__main__":
    sys.exit(main())
