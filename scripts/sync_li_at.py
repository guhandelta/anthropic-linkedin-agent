"""RETIRED for daily use: group posts now run on the Mac (scripts/post_group_queue.py).

LinkedIn cancels an `li_at` session that is used both from GitHub's servers and from your Mac,
which logs the Mac out too. Uploading the cookie to GitHub therefore breaks group posting.
`main()` refuses to upload unless you pass --i-understand-linkedin-will-log-me-out.

One-command sync of LinkedIn's `li_at` cookie (and optional API token) to GitHub Secrets.

Flow:
  1. Verifies GitHub CLI (`gh`) is installed and authenticated.
  2. Opens Playwright's persistent `browser_profile/` (separate from your daily Chrome
     session) and checks that LinkedIn accepts the session.
  3. If the session is expired (or `--relogin` is passed) and a terminal is attached,
     opens Chromium via `linkedin_groups.login_interactive()` so you can sign in once.
  4. Extracts the fresh `li_at` cookie programmatically (no Chrome DevTools copy-paste)
     and uploads it to the repository's `LI_AT` GitHub Actions secret via stdin.
  5. Optional flags:
       --include-token   Also verify & sync LINKEDIN_ACCESS_TOKEN from `.env`.
       --verify-github   Trigger `daily-post.yml` (`groups-check`) right after syncing.
       --dry-run         Verify extraction & `gh` auth without modifying GitHub secrets.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import dotenv_values  # noqa: E402
import ensure_token  # noqa: E402
import linkedin_groups  # noqa: E402


def find_gh_binary() -> str | None:
    """Locate the GitHub CLI binary even under minimal launchd PATHs."""
    found = shutil.which("gh")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh", "/usr/bin/gh"):
        if Path(candidate).exists():
            return candidate
    return None


def check_gh_ready(gh_bin: str | None = None) -> tuple[bool, str]:
    """Verify that `gh` is installed and the ACTIVE account is authenticated.

    Uses `gh api user --jq .login` rather than `gh auth status`, because `gh auth status`
    exits 1 whenever any *inactive* secondary account in the keyring has an expired token,
    even if the active account works fine.
    """
    gh = gh_bin or find_gh_binary()
    if not gh:
        return False, "GitHub CLI (`gh`) not found. Install it with: brew install gh"
    try:
        res = subprocess.run(
            [gh, "api", "user", "--jq", ".login"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except Exception as exc:
        return False, f"Failed to run `gh api user`: {exc}"
    if res.returncode != 0 or not (res.stdout or "").strip():
        detail = (res.stderr or res.stdout or "").strip()
        return False, f"GitHub CLI active account is not authenticated ({detail}). Run: gh auth login"
    return True, gh


def mask_secret(value: str) -> str:
    """Return a safe masked preview for logs (never expose full cookies/tokens)."""
    s = (value or "").strip()
    if len(s) <= 8:
        return "***"
    return f"{s[:4]}...{s[-4:]} ({len(s)} chars)"


def pick_li_at_cookie(cookies: list[dict]) -> str | None:
    """Select the best non-empty `li_at` cookie value from Playwright cookies."""
    candidates = [
        c for c in cookies
        if c.get("name") == "li_at" and str(c.get("value") or "").strip()
    ]
    if not candidates:
        return None
    # Prefer exact .www.linkedin.com or .linkedin.com domain
    for preferred in (".www.linkedin.com", "www.linkedin.com", ".linkedin.com", "linkedin.com"):
        for c in candidates:
            if c.get("domain") == preferred:
                return str(c["value"]).strip()
    return str(candidates[0]["value"]).strip()


def extract_li_at_from_profile(headless: bool = True) -> tuple[bool, str | None, str]:
    """Verify `browser_profile/` is logged in to LinkedIn and return (ok, li_at, detail).

    Temporarily hides LI_AT / LINKEDIN_COOKIE env vars so we read the real session
    stored in `browser_profile/` rather than echoing back an old env var.
    """
    saved_env = {k: os.environ.pop(k) for k in ("LI_AT", "LINKEDIN_COOKIE") if k in os.environ}
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            ctx = linkedin_groups.get_browser_context(p, headless=headless)
            page = ctx.new_page()
            try:
                if not linkedin_groups.is_logged_in(page):
                    reason = linkedin_groups.page_block_reason(page) or "not signed in"
                    return False, None, reason
                cookies = ctx.cookies(["https://www.linkedin.com"])
                li_at = pick_li_at_cookie(cookies)
                if not li_at:
                    return False, None, "Signed in, but no `li_at` cookie was found in browser_profile."
                return True, li_at, "Signed in to LinkedIn in browser_profile."
            finally:
                ctx.close()
    except Exception as exc:
        return False, None, f"Playwright extraction failed: {exc}"
    finally:
        os.environ.update(saved_env)


def push_secret_to_github(
    gh_bin: str,
    secret_name: str,
    secret_value: str,
    repo: str | None = None,
) -> tuple[bool, str]:
    """Upload a secret to GitHub Actions via stdin (never exposing value in argv)."""
    cmd = [gh_bin, "secret", "set", secret_name]
    if repo:
        cmd.extend(["--repo", repo])
    try:
        res = subprocess.run(
            cmd,
            cwd=ROOT,
            input=secret_value.strip(),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except Exception as exc:
        return False, f"Failed to run `gh secret set {secret_name}`: {exc}"
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        return False, f"`gh secret set {secret_name}` failed: {detail}"
    return True, f"Updated GitHub secret `{secret_name}` ({mask_secret(secret_value)})."


def trigger_groups_check(gh_bin: str, repo: str | None = None) -> tuple[bool, str]:
    """Trigger daily-post.yml in `groups-check` mode to verify GitHub accepts the new LI_AT."""
    cmd = [gh_bin, "workflow", "run", "daily-post.yml", "-f", "run_mode=groups-check"]
    if repo:
        cmd.extend(["--repo", repo])
    try:
        res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=30, check=False)
    except Exception as exc:
        return False, f"Could not trigger groups-check workflow: {exc}"
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        return False, f"Could not trigger groups-check workflow: {detail}"
    return True, "Triggered `Daily LinkedIn post` (`groups-check`) on GitHub Actions."


def sync(
    relogin: bool = False,
    no_login: bool = False,
    include_token: bool = False,
    verify_github: bool = False,
    dry_run: bool = False,
    repo: str | None = None,
) -> int:
    """Run the full Playwright -> GitHub Secrets sync workflow."""
    gh_ok, gh_or_err = check_gh_ready()
    if not gh_ok:
        print(f"❌ {gh_or_err}")
        return 1
    gh_bin = gh_or_err
    print(f"✅ GitHub CLI ready ({gh_bin}).")

    interactive_tty = bool(sys.stdin and sys.stdin.isatty()) and not no_login

    if relogin:
        if not interactive_tty:
            print("❌ `--relogin` requires an interactive terminal.")
            return 1
        print("🔄 Opening Chromium for fresh LinkedIn login...")
        linkedin_groups.login_interactive()

    ok, li_at, detail = extract_li_at_from_profile(headless=True)
    if not ok or not li_at:
        print(f"⚠️ Local browser_profile session not ready: {detail}")
        if interactive_tty and not relogin:
            print("🔄 Opening Chromium so you can sign in to LinkedIn once...")
            linkedin_groups.login_interactive()
            ok, li_at, detail = extract_li_at_from_profile(headless=True)
        if not ok or not li_at:
            msg = (
                f"❌ Could not extract a valid `li_at` cookie ({detail}).\n"
                "   Run `./.venv/bin/python scripts/sync_li_at.py` in your Mac terminal to sign in."
            )
            print(msg)
            if no_login:
                ensure_token.notify_telegram(
                    "⚠️ Mac LI_AT auto-sync could not refresh GitHub's `LI_AT` secret "
                    f"({detail}). Run `./.venv/bin/python scripts/sync_li_at.py` on your Mac once."
                )
            return 2

    print(f"✅ Extracted fresh `li_at` cookie from browser_profile: {mask_secret(li_at)}")

    if dry_run:
        print("ℹ️ Dry run — skipping GitHub secret upload.")
    else:
        pushed, msg = push_secret_to_github(gh_bin, "LI_AT", li_at, repo=repo)
        if not pushed:
            print(f"❌ {msg}")
            return 1
        print(f"✅ {msg}")

    if include_token:
        env_vals = dotenv_values(ROOT / ".env") if (ROOT / ".env").exists() else {}
        token = (env_vals.get("LINKEDIN_ACCESS_TOKEN") or os.getenv("LINKEDIN_ACCESS_TOKEN") or "").strip()
        tok_status, tok_detail = ensure_token.verify_linkedin_token(token)
        if tok_status != "ok":
            print(f"⚠️ Skipping LINKEDIN_ACCESS_TOKEN sync: token not valid ({tok_detail}).")
            print("   Run `./.venv/bin/python linkedin_auth.py` first to refresh it.")
            return 3
        if dry_run:
            print(f"ℹ️ Dry run — LINKEDIN_ACCESS_TOKEN verified ({tok_detail}), skipping upload.")
        else:
            pushed, msg = push_secret_to_github(gh_bin, "LINKEDIN_ACCESS_TOKEN", token, repo=repo)
            if not pushed:
                print(f"❌ {msg}")
                return 1
            print(f"✅ {msg}")

    if verify_github and not dry_run:
        trig_ok, trig_msg = trigger_groups_check(gh_bin, repo=repo)
        print(("✅ " if trig_ok else "⚠️ ") + trig_msg)

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync LinkedIn `li_at` cookie from Playwright browser_profile to GitHub Actions secret."
    )
    parser.add_argument("--relogin", action="store_true", help="Force interactive Chromium login before extracting `li_at`.")
    parser.add_argument("--no-login", action="store_true", help="Never open an interactive browser window (fail if session expired).")
    parser.add_argument("--include-token", action="store_true", help="Also verify and sync LINKEDIN_ACCESS_TOKEN from `.env`.")
    parser.add_argument("--verify-github", action="store_true", help="Trigger `daily-post.yml` (`groups-check`) after syncing.")
    parser.add_argument("--dry-run", action="store_true", help="Check extraction & `gh` auth without updating GitHub secrets.")
    parser.add_argument("--repo", default=None, help="Optional GitHub repo in `owner/name` format (defaults to current repo).")
    parser.add_argument("--i-understand-linkedin-will-log-me-out", dest="force", action="store_true",
                        help="Upload anyway (LinkedIn will likely end this session on the Mac too).")
    args = parser.parse_args(argv)
    if not args.force and not args.dry_run:
        print("⛔ Not uploading li_at to GitHub: LinkedIn cancels a cookie used from GitHub's servers,\n"
              "   which logs your Mac out as well. Group posts now run on this Mac.\n"
              "   Sign in once with: ./.venv/bin/python linkedin_groups.py --login\n"
              "   and install the poster with: ./setup_mac_group_poster.sh")
        return 3
    return sync(
        relogin=args.relogin,
        no_login=args.no_login,
        include_token=args.include_token,
        verify_github=args.verify_github,
        dry_run=args.dry_run,
        repo=args.repo,
    )


if __name__ == "__main__":
    sys.exit(main())
