"""Hand-off of LinkedIn group posts from GitHub Actions to the owner's Mac.

Why this exists:
LinkedIn treats its `li_at` sign-in cookie like a wristband. When the same cookie is used from a
GitHub (Microsoft data-centre) server and from the owner's Mac, LinkedIn decides it was stolen and
ends the session everywhere, which also logs the Mac out. So the cookie must never leave the Mac.

How it works:
1. A GitHub run posts to the personal wall with the official API (no cookie needed), then calls
   `enqueue()`. That writes a small JSON note to `state/group_queue/` (committed to main by the
   workflow) and copies the image into `output/group_queue/` (uploaded as the run's `output`
   download).
2. On the Mac, `scripts/post_group_queue.py` (a LaunchAgent) reads new notes from origin/main,
   downloads the image with `gh run download`, and posts to the groups with the Mac's own
   signed-in `browser_profile/`.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parent
QUEUE_DIR = ROOT / "state" / "group_queue"
OUTPUT_DIR = ROOT / "output"
KEEP_DAYS = 14


def groups_via_mac() -> bool:
    """True when this run must leave group posts for the Mac instead of posting them itself."""
    return os.getenv("GROUPS_VIA_MAC", "").strip().lower() in ("1", "true", "yes", "on")


def enqueue(post: str, image_path: Path | str | None, groups: list[str], post_urn: str = "",
            queue_dir: Path = QUEUE_DIR, output_dir: Path = OUTPUT_DIR) -> dict:
    """Write a group-post note for the Mac and return it."""
    now = datetime.now(timezone.utc)
    item_id = now.strftime("%Y%m%dT%H%M%SZ") + f"-{os.getpid()}"
    item = {
        "id": item_id,
        "created": now.isoformat(timespec="seconds"),
        "text": post,
        "groups": list(groups),
        "post_urn": post_urn,
        "run_id": os.getenv("GITHUB_RUN_ID", ""),
        "repository": os.getenv("GITHUB_REPOSITORY", ""),
        "image": "",
    }
    if image_path and Path(image_path).exists():
        src = Path(image_path)
        dest_dir = output_dir / "group_queue"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{item_id}{src.suffix.lower()}"
        shutil.copyfile(src, dest)
        # Path inside the run's `output` download (upload-artifact drops the leading output/)
        item["image"] = f"group_queue/{dest.name}"
    queue_dir.mkdir(parents=True, exist_ok=True)
    (queue_dir / f"{item_id}.json").write_text(json.dumps(item, indent=2, ensure_ascii=False) + "\n")
    return item


def item_age_days(item: dict, now: float | None = None) -> float:
    """How many days ago the note was written (a very large number if the date is unreadable)."""
    try:
        created = datetime.fromisoformat(item["created"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return float("inf")
    return ((now or time.time()) - created) / 86400


def prune(queue_dir: Path = QUEUE_DIR, days: float = KEEP_DAYS) -> list[str]:
    """Delete notes older than `days` so the folder stays small. Returns the removed file names."""
    removed = []
    if not queue_dir.exists():
        return removed
    for path in sorted(queue_dir.glob("*.json")):
        try:
            item = json.loads(path.read_text())
        except (OSError, ValueError):
            item = {}
        if item_age_days(item) > days:
            path.unlink()
            removed.append(path.name)
    return removed


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Maintain the GitHub -> Mac group-post queue.")
    ap.add_argument("command", choices=["prune"])
    ap.add_argument("--dir", default=str(QUEUE_DIR))
    ap.add_argument("--days", type=float, default=KEEP_DAYS)
    args = ap.parse_args()
    for name in prune(Path(args.dir), args.days):
        print(f"Removed old group-post note {name}")
