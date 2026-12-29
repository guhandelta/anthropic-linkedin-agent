"""Renew the LinkedIn posting token on the Mac and copy it to GitHub, in one command.

LinkedIn's API token (LINKEDIN_ACCESS_TOKEN, used for the wall post) lasts 60 days, and LinkedIn
gives apps like this one no way to renew it without you signing in. This script makes that a
one-minute job:

  1. Runs linkedin_auth.py: your browser opens, you sign in and click Allow, and the new token
     and its expiry date are saved in .env.
  2. Checks that LinkedIn accepts the new token.
  3. Uploads it to the LINKEDIN_ACCESS_TOKEN GitHub secret, and the expiry date to the
     LINKEDIN_TOKEN_EXPIRES_AT GitHub variable, so GitHub runs can remind you on Telegram
     5 days before the next expiry.
  4. Sends a Telegram confirmation with the new expiry date.

Usage:
  ./.venv/bin/python scripts/renew_linkedin_token.py             # sign in, then upload
  ./.venv/bin/python scripts/renew_linkedin_token.py --no-login  # upload the token already in .env
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import dotenv_values  # noqa: E402

import ensure_token  # noqa: E402
from scripts.sync_li_at import check_gh_ready, push_secret_to_github  # noqa: E402

ENV_PATH = ROOT / ".env"


def run_login() -> bool:
    """Open LinkedIn's sign-in page via linkedin_auth.py. True when it finished without error."""
    res = subprocess.run([sys.executable, str(ROOT / "linkedin_auth.py")], cwd=ROOT, check=False)
    return res.returncode == 0


def set_github_variable(gh: str, name: str, value: str) -> tuple[bool, str]:
    """Store a non-secret value (the expiry date) as a GitHub Actions variable."""
    res = subprocess.run([gh, "variable", "set", name, "--body", value], cwd=ROOT,
                         capture_output=True, text=True, timeout=30, check=False)
    if res.returncode != 0:
        return False, f"`gh variable set {name}` failed: {(res.stderr or res.stdout).strip()}"
    return True, f"Updated GitHub variable `{name}`."


def renew(no_login: bool = False) -> int:
    ok, gh = check_gh_ready()
    if not ok:
        print(f"❌ {gh}")
        return 1

    if not no_login:
        print("🔑 Step 1/3: opening LinkedIn in your browser. Sign in and click Allow...")
        if not run_login():
            print("❌ LinkedIn sign-in did not finish. Run this command again.")
            return 1

    values = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    token = (values.get("LINKEDIN_ACCESS_TOKEN") or "").strip()
    expires = (values.get("LINKEDIN_TOKEN_EXPIRES_AT") or "").strip()

    print("🔍 Step 2/3: checking that LinkedIn accepts the new token...")
    status, detail = ensure_token.verify_linkedin_token(token)
    if status != "ok":
        print(f"❌ LinkedIn did not accept the token ({detail}). Run this command again.")
        return 1
    print(f"✅ Token works ({detail}).")

    print("☁️ Step 3/3: copying it to GitHub...")
    pushed, msg = push_secret_to_github(gh, "LINKEDIN_ACCESS_TOKEN", token)
    print(("✅ " if pushed else "❌ ") + msg)
    if not pushed:
        return 1
    when = "in about 60 days"
    if expires.isdigit():
        var_ok, var_msg = set_github_variable(gh, "LINKEDIN_TOKEN_EXPIRES_AT", expires)
        print(("✅ " if var_ok else "⚠️ ") + var_msg)
        when = "on " + time.strftime("%d %b %Y", time.localtime(int(expires)))

    done = (f"✅ LinkedIn posting token renewed. It expires {when}; "
            "you'll get a reminder here 5 days before. You can run the daily post again now.")
    print(done)
    ensure_token.notify_telegram(done)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Renew the LinkedIn posting token and copy it to GitHub.")
    ap.add_argument("--no-login", action="store_true",
                    help="Skip the browser sign-in and upload the token already saved in .env.")
    return renew(no_login=ap.parse_args(argv).no_login)


if __name__ == "__main__":
    sys.exit(main())
