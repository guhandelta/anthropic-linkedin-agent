"""Mac side of the group-post hand-off: post GitHub's queued group posts with the Mac's own login.

Run by a LaunchAgent every 10 minutes and whenever the Mac wakes (see setup_mac_group_poster.sh).
Each run:
  1. `git fetch origin main` (the working tree is never touched) and lists the notes in
     origin/main:state/group_queue/.
  2. Skips notes already handled on this Mac (state/group_queue_done.json, never committed).
  3. Checks that `browser_profile/` is still signed in. If not, sends one Telegram alert (at most
     every 12 hours) asking you to run `linkedin_groups.py --login`, and tries again next run.
  4. Downloads the post's image from the GitHub run (`gh run download`) and posts the text and
     image to every listed group with linkedin_groups.post_to_groups().
  5. Records the result and sends a Telegram summary.

The `li_at` cookie is read only from `browser_profile/` and never leaves this Mac.

Flags:
  --check     Only check the LinkedIn session and list waiting posts; post nothing.
  --dry-run   Show what would be posted; post nothing and record nothing.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

import group_queue  # noqa: E402

load_dotenv(ROOT / ".env")  # Telegram bot token and chat id

STATE_DIR = ROOT / "state"
DONE_PATH = STATE_DIR / "group_queue_done.json"
ALERT_PATH = STATE_DIR / "group_queue_alert.json"
LOCK_PATH = STATE_DIR / "group_queue.lock"
QUEUE_PATH_IN_GIT = "state/group_queue/"
MAX_AGE_DAYS = 7          # older posts are skipped rather than posted late
ALERT_EVERY_S = 12 * 3600


def git(*args: str, binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=not binary,
                          timeout=120, check=False)


def fetch_queue() -> tuple[list[dict], str]:
    """Notes on origin/main, oldest first. Returns (items, error)."""
    res = git("fetch", "--quiet", "origin", "main")
    if res.returncode != 0:
        return [], f"git fetch failed: {(res.stderr or '').strip()}"
    res = git("ls-tree", "--name-only", "origin/main", QUEUE_PATH_IN_GIT)
    if res.returncode != 0:
        return [], ""
    items = []
    for name in sorted(n for n in res.stdout.split() if n.endswith(".json")):
        shown = git("show", f"origin/main:{name}")
        try:
            items.append(json.loads(shown.stdout))
        except (ValueError, TypeError):
            print(f"Skipping unreadable note {name}")
    return items, ""


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def notify(text: str) -> None:
    import ensure_token
    ensure_token.notify_telegram(text)


def alert_login_lost(detail: str) -> None:
    """Tell the owner once every 12 hours that the Mac's LinkedIn login needs renewing."""
    last = load_json(ALERT_PATH, {}).get("sent", 0)
    if time.time() - last < ALERT_EVERY_S:
        return
    notify("⚠️ Your Mac is no longer signed in to LinkedIn, so queued group posts are waiting "
           f"({detail}).\nOn the Mac, run `./.venv/bin/python linkedin_groups.py --login` and sign "
           "in once. The waiting posts go out automatically after that.")
    save_json(ALERT_PATH, {"sent": time.time()})


def session_ok() -> tuple[bool, str]:
    import linkedin_groups
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = linkedin_groups.get_browser_context(p, headless=True)
        try:
            page = ctx.new_page()
            if linkedin_groups.is_logged_in(page):
                return True, "signed in"
            return False, linkedin_groups.page_block_reason(page) or "not signed in"
        finally:
            ctx.close()


def download_image(item: dict, dest_dir: Path) -> Path | None:
    """Fetch the post's image from the GitHub run's `output` download, or None if it has none."""
    rel = item.get("image")
    if not rel:
        return None
    from scripts.sync_li_at import find_gh_binary

    gh = find_gh_binary()
    if not gh:
        raise RuntimeError("GitHub CLI (`gh`) not found. Install it with: brew install gh")
    cmd = [gh, "run", "download", str(item["run_id"]), "-n", "output", "-D", str(dest_dir)]
    if item.get("repository"):
        cmd += ["-R", item["repository"]]
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=300, check=False)
    path = dest_dir / rel
    if res.returncode != 0 or not path.exists():
        raise RuntimeError(f"could not download the image from run {item.get('run_id')}: "
                           f"{(res.stderr or res.stdout or 'file missing').strip()}")
    return path


def run(check: bool = False, dry_run: bool = False) -> int:
    # Never let an old cookie from .env or the shell overwrite the Mac's real signed-in profile
    for key in ("LI_AT", "LINKEDIN_COOKIE"):
        os.environ.pop(key, None)

    items, err = fetch_queue()
    if err:
        print(f"❌ {err}")
        return 1
    done = load_json(DONE_PATH, {})
    pending = [i for i in items if i.get("id") and i["id"] not in done]
    print(f"{len(items)} queued group post(s) on GitHub, {len(pending)} not yet handled on this Mac.")
    if not pending and not check:
        return 0

    ok, detail = session_ok()
    print(("✅ " if ok else "❌ ") + f"LinkedIn session on this Mac: {detail}")
    if check:
        for i in pending:
            print(f"  waiting: {i['id']} -> {len(i.get('groups', []))} groups")
        return 0 if ok else 2
    if not ok:
        alert_login_lost(detail)
        return 2
    save_json(ALERT_PATH, {"sent": 0})

    import linkedin_groups

    for item in pending:
        groups = item.get("groups") or []
        if group_queue.item_age_days(item) > MAX_AGE_DAYS:
            print(f"Skipping {item['id']}: older than {MAX_AGE_DAYS} days.")
            if not dry_run:
                done[item["id"]] = {"status": "skipped-too-old", "at": time.time()}
                save_json(DONE_PATH, done)
            continue
        if dry_run:
            print(f"Would post {item['id']} to {len(groups)} groups:\n{item.get('text', '')[:200]}...")
            continue
        # Record first, so a crash halfway can never post the same thing twice
        done[item["id"]] = {"status": "started", "at": time.time()}
        save_json(DONE_PATH, done)
        with tempfile.TemporaryDirectory() as tmp:
            try:
                image = download_image(item, Path(tmp))
            except Exception as e:  # noqa: BLE001
                done[item["id"]] = {"status": "image-failed", "at": time.time(), "error": str(e)}
                save_json(DONE_PATH, done)
                notify(f"⚠️ Your Mac could not post to the groups: {e}")
                continue
            delay = int(os.getenv("GROUP_DELAY_SECONDS", "12"))
            res = linkedin_groups.post_to_groups(groups, item.get("text", ""), image,
                                                 delay_seconds=delay)
        posted, failed = res.get("success", []), res.get("failed", [])
        done[item["id"]] = {"status": "done", "at": time.time(), "success": posted, "failed": failed}
        save_json(DONE_PATH, done)
        if len(posted) == len(groups):
            notify(f"🎉 Your Mac posted today's post to all {len(posted)} LinkedIn groups.")
        else:
            extra = f"\n\n{res['error']}" if res.get("error") else ""
            notify(f"⚠️ Your Mac posted to {len(posted)} of {len(groups)} LinkedIn groups."
                   + (" Not posted: " + ", ".join(failed) if failed else "") + extra)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Post GitHub's queued LinkedIn group posts from this Mac.")
    ap.add_argument("--check", action="store_true", help="Only check the session and list waiting posts.")
    ap.add_argument("--dry-run", action="store_true", help="Show what would be posted; post nothing.")
    args = ap.parse_args(argv)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_PATH, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("Another run is already posting; exiting.")
            return 0
        return run(check=args.check, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
