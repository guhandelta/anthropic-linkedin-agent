"""Group posts are handed from GitHub to the Mac, so the li_at cookie never leaves the Mac."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

import agent
import group_queue
from scripts import post_group_queue as pgq
from scripts import sync_li_at


# ---------------------------------------------------------------- GitHub side: enqueue & prune

def test_enqueue_writes_a_note_and_copies_the_image(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    img = tmp_path / "infographic_1.PNG"
    img.write_bytes(b"png")
    item = group_queue.enqueue("Hello groups", img, ["g1", "g2"], post_urn="urn:li:share:9",
                               queue_dir=tmp_path / "q", output_dir=tmp_path / "out")
    saved = json.loads((tmp_path / "q" / f"{item['id']}.json").read_text())
    assert saved["text"] == "Hello groups" and saved["groups"] == ["g1", "g2"]
    assert saved["run_id"] == "123" and saved["repository"] == "me/repo"
    assert saved["image"] == f"group_queue/{item['id']}.png"
    assert (tmp_path / "out" / saved["image"]).read_bytes() == b"png"


def test_enqueue_without_image(tmp_path):
    item = group_queue.enqueue("t", None, ["g"], queue_dir=tmp_path / "q", output_dir=tmp_path / "o")
    assert item["image"] == ""


def test_prune_removes_only_old_notes(tmp_path):
    q = tmp_path / "q"
    q.mkdir()
    old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    (q / "old.json").write_text(json.dumps({"created": old}))
    (q / "new.json").write_text(json.dumps({"created": datetime.now(timezone.utc).isoformat()}))
    assert group_queue.prune(q, days=14) == ["old.json"]
    assert [p.name for p in q.iterdir()] == ["new.json"]


def test_agent_queues_groups_for_the_mac_instead_of_posting(monkeypatch, tmp_path):
    mock_li = MagicMock()
    mock_li.post_text.return_value = "urn:li:share:1"
    monkeypatch.setattr(agent, "LinkedInClient", MagicMock(return_value=mock_li))
    groups = MagicMock()
    monkeypatch.setattr(agent, "post_to_groups", groups)
    queued = []
    monkeypatch.setattr(agent.group_queue, "enqueue", lambda *a, **kw: queued.append((a, kw)) or {})
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "fake")
    monkeypatch.setenv("POST_TO_GROUPS", "true")
    monkeypatch.setenv("GROUPS_VIA_MAC", "1")
    monkeypatch.setitem(agent.CFG, "linkedin", {"api_version": "202610", "target_groups": ["g1", "g2"],
                                                "group_delay_seconds": 0})
    tg = MagicMock()
    urn = agent.publish_to_linkedin_and_groups(post="p", image_path=None, headline="h", sources=[],
                                               draft_id="d", message_id=1, tg=tg)
    assert urn == "urn:li:share:1"
    groups.assert_not_called()
    assert queued and queued[0][0][2] == ["g1", "g2"] and queued[0][1]["post_urn"] == "urn:li:share:1"
    assert "Your Mac will post it to 2" in tg._call.call_args.kwargs["text"]


# ---------------------------------------------------------------- Mac side: post_group_queue

def _note(item_id="n1", days_old=0.0, image=""):
    created = (datetime.now(timezone.utc) - timedelta(days=days_old)).isoformat()
    return {"id": item_id, "created": created, "text": "Post text", "groups": ["g1", "g2"],
            "run_id": "77", "repository": "me/repo", "image": image}


@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setattr(pgq, "DONE_PATH", tmp_path / "done.json")
    monkeypatch.setattr(pgq, "ALERT_PATH", tmp_path / "alert.json")
    sent = []
    monkeypatch.setattr(pgq, "notify", sent.append)
    monkeypatch.setattr(pgq, "session_ok", lambda: (True, "signed in"))
    monkeypatch.setattr(pgq, "download_image", lambda item, d: None)
    posted = []

    def fake_post(groups, text, image, delay_seconds=12, **kw):
        posted.append((groups, text, image))
        return {"success": list(groups), "failed": []}

    import linkedin_groups
    monkeypatch.setattr(linkedin_groups, "post_to_groups", fake_post)
    monkeypatch.setenv("GROUP_DELAY_SECONDS", "0")
    return {"sent": sent, "posted": posted, "tmp": tmp_path}


def test_mac_posts_each_note_once(mac, monkeypatch):
    monkeypatch.setattr(pgq, "fetch_queue", lambda: ([_note("a"), _note("b")], ""))
    assert pgq.run() == 0
    assert [p[0] for p in mac["posted"]] == [["g1", "g2"], ["g1", "g2"]]
    assert sum("all 2" in m for m in mac["sent"]) == 2
    assert pgq.run() == 0  # second run: nothing new
    assert len(mac["posted"]) == 2
    done = json.loads(pgq.DONE_PATH.read_text())
    assert done["a"]["status"] == "done" and done["a"]["success"] == ["g1", "g2"]


def test_mac_never_uses_a_cookie_from_env(mac, monkeypatch):
    monkeypatch.setenv("LI_AT", "stale")
    monkeypatch.setenv("LINKEDIN_COOKIE", "stale")
    monkeypatch.setattr(pgq, "fetch_queue", lambda: ([], ""))
    pgq.run()
    import os
    assert "LI_AT" not in os.environ and "LINKEDIN_COOKIE" not in os.environ


def test_mac_login_lost_alerts_once_and_keeps_the_post_waiting(mac, monkeypatch):
    monkeypatch.setattr(pgq, "fetch_queue", lambda: ([_note("a")], ""))
    monkeypatch.setattr(pgq, "session_ok", lambda: (False, "LinkedIn sent the browser to /login/"))
    assert pgq.run() == 2
    assert pgq.run() == 2
    assert len(mac["sent"]) == 1 and "linkedin_groups.py --login" in mac["sent"][0]
    assert mac["posted"] == []
    # After signing in again, the waiting post goes out
    monkeypatch.setattr(pgq, "session_ok", lambda: (True, "signed in"))
    assert pgq.run() == 0
    assert len(mac["posted"]) == 1


def test_mac_skips_very_old_notes(mac, monkeypatch):
    monkeypatch.setattr(pgq, "fetch_queue", lambda: ([_note("old", days_old=10)], ""))
    assert pgq.run() == 0
    assert mac["posted"] == []
    assert json.loads(pgq.DONE_PATH.read_text())["old"]["status"] == "skipped-too-old"


def test_mac_reports_partial_group_posts(mac, monkeypatch):
    import linkedin_groups
    monkeypatch.setattr(pgq, "fetch_queue", lambda: ([_note("a")], ""))
    monkeypatch.setattr(linkedin_groups, "post_to_groups",
                        lambda g, t, i, delay_seconds=12, **kw: {"success": ["g1"], "failed": ["g2"]})
    pgq.run()
    assert "1 of 2" in mac["sent"][-1] and "g2" in mac["sent"][-1]


def test_mac_dry_run_posts_and_records_nothing(mac, monkeypatch):
    monkeypatch.setattr(pgq, "fetch_queue", lambda: ([_note("a")], ""))
    assert pgq.run(dry_run=True) == 0
    assert mac["posted"] == [] and not pgq.DONE_PATH.exists()


def test_mac_image_download_failure_is_reported(mac, monkeypatch):
    monkeypatch.setattr(pgq, "fetch_queue", lambda: ([_note("a", image="group_queue/a.png")], ""))

    def boom(item, d):
        raise RuntimeError("could not download the image from run 77")

    monkeypatch.setattr(pgq, "download_image", boom)
    pgq.run()
    assert mac["posted"] == [] and "could not download" in mac["sent"][-1]


def test_download_image_uses_gh_run_download(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        (tmp_path / "group_queue").mkdir()
        (tmp_path / "group_queue" / "a.png").write_bytes(b"x")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(sync_li_at, "find_gh_binary", lambda: "/bin/gh")
    monkeypatch.setattr(pgq.subprocess, "run", fake_run)
    path = pgq.download_image(_note("a", image="group_queue/a.png"), tmp_path)
    assert path == tmp_path / "group_queue" / "a.png"
    assert calls[0][:4] == ["/bin/gh", "run", "download", "77"] and "-R" in calls[0]


# ---------------------------------------------------------------- old sync is retired

def test_sync_li_at_refuses_to_upload_by_default(monkeypatch, capsys):
    monkeypatch.setattr(sync_li_at, "sync", lambda **kw: pytest.fail("must not upload"))
    assert sync_li_at.main([]) == 3
    assert "logs your Mac out" in capsys.readouterr().out


def test_setup_mac_group_poster_retires_the_old_sync():
    from pathlib import Path
    text = (Path(group_queue.__file__).parent / "setup_mac_group_poster.sh").read_text()
    assert "com.guha.linkedin-li-at-sync" in text and "post_group_queue.py" in text
    assert "<key>StartInterval</key>" in text and "<key>RunAtLoad</key>" in text
