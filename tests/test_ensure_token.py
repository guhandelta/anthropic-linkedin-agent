"""Unit & integration tests for ensure_token.py preflight auth/cookie checks and fallbacks."""

from __future__ import annotations

import pytest

import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import requests
import ensure_token as et


ROOT = Path(et.__file__).parent


class _FakeResponse:
    def __init__(self, status_code: int, body: dict | None = None):
        self.status_code = status_code
        self._body = body or {}

    def json(self):
        return self._body


def test_verify_token_ok(monkeypatch):
    monkeypatch.setattr(et.requests, "get", lambda *a, **kw: _FakeResponse(200, {"name": "Guha"}))
    status, detail = et.verify_linkedin_token("valid-tok")
    assert status == "ok" and "Guha" in detail


def test_verify_token_missing():
    status, _ = et.verify_linkedin_token("")
    assert status == "missing"


def test_verify_token_expired_401(monkeypatch):
    monkeypatch.setattr(et.requests, "get", lambda *a, **kw: _FakeResponse(401))
    status, detail = et.verify_linkedin_token("bad-tok")
    assert status == "expired" and "401" in detail


def test_verify_token_retries_network_error_and_recovers(monkeypatch):
    calls = {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] < 2:
            raise requests.ConnectionError("transient")
        return _FakeResponse(200, {"sub": "abc"})

    monkeypatch.setattr(et.requests, "get", flaky)
    monkeypatch.setattr(et.time, "sleep", lambda _: None)
    status, detail = et.verify_linkedin_token("tok", retries=2)
    assert status == "ok" and calls["n"] == 2 and detail == "abc"


def test_verify_token_exhausts_5xx_retries_as_network_error(monkeypatch):
    calls = {"n": 0}

    def server_err(*a, **kw):
        calls["n"] += 1
        return _FakeResponse(503)

    monkeypatch.setattr(et.requests, "get", server_err)
    monkeypatch.setattr(et.time, "sleep", lambda _: None)
    status, detail = et.verify_linkedin_token("tok", retries=2)
    assert status == "network_error" and calls["n"] == 3 and "503" in detail


def test_can_use_interactive_browser_respects_headless_and_tty(monkeypatch):
    monkeypatch.delenv("NO_BROWSER", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(et.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert et.can_use_interactive_browser(require_tty=True) is False

    monkeypatch.setattr(et.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    assert et.can_use_interactive_browser(require_tty=True) is True
    assert et.can_use_interactive_browser(require_tty=True, no_refresh=True) is False

    monkeypatch.setenv("NO_BROWSER", "1")
    assert et.can_use_interactive_browser(require_tty=True) is False


def test_check_expiry_warning(monkeypatch):
    monkeypatch.setenv(et.EXPIRES_KEY, str(int(time.time() + 2 * 86400)))
    assert et.check_expiry_warning() is not None

    monkeypatch.setenv(et.EXPIRES_KEY, str(int(time.time() + 20 * 86400)))
    assert et.check_expiry_warning() is None

    monkeypatch.setenv(et.EXPIRES_KEY, "not-a-number")
    assert et.check_expiry_warning() is None


def test_run_oauth_refresh_checks_credentials_and_port_and_timeout(monkeypatch):
    monkeypatch.delenv("LINKEDIN_CLIENT_ID", raising=False)
    monkeypatch.delenv("LINKEDIN_CLIENT_SECRET", raising=False)
    assert et.run_oauth_refresh() is False

    monkeypatch.setenv("LINKEDIN_CLIENT_ID", "id")
    monkeypatch.setenv("LINKEDIN_CLIENT_SECRET", "sec")
    monkeypatch.setattr(et, "is_port_free", lambda *a, **kw: False)
    assert et.run_oauth_refresh() is False

    monkeypatch.setattr(et, "is_port_free", lambda *a, **kw: True)

    def timed_out(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="linkedin_auth.py", timeout=5)

    monkeypatch.setattr(et.subprocess, "run", timed_out)
    assert et.run_oauth_refresh(timeout_seconds=5) is False


def test_run_oauth_refresh_records_parsed_expiry(monkeypatch):
    recorded = []
    monkeypatch.setenv("LINKEDIN_CLIENT_ID", "id")
    monkeypatch.setenv("LINKEDIN_CLIENT_SECRET", "sec")
    monkeypatch.setattr(et, "is_port_free", lambda *a, **kw: True)
    monkeypatch.setattr(et, "record_expiry", lambda d: recorded.append(d))
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(
        et.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0,
            stdout="✅ Successfully saved LINKEDIN_ACCESS_TOKEN to .env (valid for approximately 59 days).\n",
        ),
    )
    assert et.run_oauth_refresh(timeout_seconds=10) is True
    assert recorded == [59]


def test_preflight_fails_fast_on_expired_token_in_headless_mode(monkeypatch):
    alerts = []
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "expired")
    monkeypatch.setenv("NO_BROWSER", "1")
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("expired", "HTTP 401"))
    monkeypatch.setattr(et, "notify_telegram", lambda msg: alerts.append(msg))

    rc = et.run_preflight(no_refresh=True, skip_groups=True)
    assert rc == 1
    assert alerts and "BEFORE generating" in alerts[0]


def test_preflight_refreshes_expired_token_locally(monkeypatch):
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "old")
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "can_use_interactive_browser", lambda **kw: True)

    states = iter([("expired", "HTTP 401"), ("ok", "Guha")])
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: next(states))
    monkeypatch.setattr(et, "run_oauth_refresh", lambda: True)

    rc = et.run_preflight(no_refresh=False, skip_groups=True)
    assert rc == 0


def test_preflight_network_error_fallback_and_strict_mode(monkeypatch):
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "tok")
    monkeypatch.delenv("STRICT_PREFLIGHT", raising=False)
    monkeypatch.delenv("LINKEDIN_TOKEN_EXPIRES_AT", raising=False)
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("network_error", "DNS failed"))

    assert et.run_preflight(no_refresh=True, skip_groups=True) == 0

    monkeypatch.setenv("STRICT_PREFLIGHT", "1")
    assert et.run_preflight(no_refresh=True, skip_groups=True) == 1

    monkeypatch.delenv("STRICT_PREFLIGHT", raising=False)
    monkeypatch.setenv(et.EXPIRES_KEY, str(int(time.time() - 100)))
    assert et.run_preflight(no_refresh=True, skip_groups=True) == 1


def test_preflight_groups_failure_blocks_only_when_groups_are_required(monkeypatch):
    alerts = []
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "good")
    monkeypatch.setenv("POST_TO_GROUPS", "true")
    monkeypatch.setenv("REQUIRE_GROUPS", "1")
    monkeypatch.delenv("GROUPS_VIA_MAC", raising=False)
    monkeypatch.setenv("NO_BROWSER", "1")
    monkeypatch.delenv("ALLOW_WALL_ONLY_FALLBACK", raising=False)
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("ok", "Guha"))
    monkeypatch.setattr(et, "load_target_groups", lambda: ["https://www.linkedin.com/groups/1/"])
    monkeypatch.setattr(
        et,
        "check_groups_session",
        lambda groups: {"ok": False, "logged_in": False, "post_box": False, "detail": "authwall"},
    )
    monkeypatch.setattr(et, "notify_telegram", lambda msg: alerts.append(msg))

    rc = et.run_preflight(no_refresh=True, skip_groups=False)
    assert rc == 2
    assert alerts and "Groups session" in alerts[0]


def test_preflight_groups_failure_allows_wall_only_fallback(monkeypatch):
    alerts = []
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "good")
    monkeypatch.setenv("POST_TO_GROUPS", "true")
    monkeypatch.setenv("NO_BROWSER", "1")
    monkeypatch.setenv("ALLOW_WALL_ONLY_FALLBACK", "1")
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("ok", "Guha"))
    monkeypatch.setattr(et, "load_target_groups", lambda: ["https://www.linkedin.com/groups/1/"])
    monkeypatch.setattr(
        et,
        "check_groups_session",
        lambda groups: {"ok": False, "logged_in": False, "post_box": False, "detail": "authwall"},
    )
    monkeypatch.setattr(et, "notify_telegram", lambda msg: alerts.append(msg))

    rc = et.run_preflight(no_refresh=True, skip_groups=False)
    assert rc == 0
    assert alerts and "wall-only" in alerts[0]


def test_preflight_skips_groups_when_post_to_groups_false(monkeypatch):
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "good")
    monkeypatch.setenv("POST_TO_GROUPS", "false")
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("ok", "Guha"))
    called = []
    monkeypatch.setattr(et, "check_groups_session", lambda groups: called.append(groups) or {"ok": True})

    rc = et.run_preflight(no_refresh=True, skip_groups=False)
    assert rc == 0
    assert not called


def test_preflight_groups_interactive_refresh_recovers(monkeypatch):
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "good")
    monkeypatch.setenv("POST_TO_GROUPS", "true")
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("ok", "Guha"))
    monkeypatch.setattr(et, "load_target_groups", lambda: ["https://www.linkedin.com/groups/1/"])
    monkeypatch.setattr(et, "can_use_interactive_browser", lambda **kw: True)
    monkeypatch.setattr(et, "run_groups_login_refresh", lambda: True)

    checks = iter([
        {"ok": False, "detail": "expired"},
        {"ok": True, "detail": "Signed in, post box visible"},
    ])
    monkeypatch.setattr(et, "check_groups_session", lambda groups: next(checks))

    rc = et.run_preflight(no_refresh=False, skip_groups=False)
    assert rc == 0


def test_workflow_and_scripts_wire_preflight_cleanly():
    wf = (ROOT / ".github/workflows/daily-post.yml").read_text()
    assert "id: preflight" in wf
    assert "python ensure_token.py --no-refresh" in wf
    assert "steps.preflight.outcome != 'failure'" in wf
    assert 'POST_TO_GROUPS: "true"' in wf
    # The li_at cookie must never reach GitHub: LinkedIn then logs the Mac out too
    assert "LI_AT" not in wf
    assert 'GROUPS_VIA_MAC: "1"' in wf

    run_sh = (ROOT / "run.sh").read_text()
    assert "ensure_token.py" in run_sh
    assert "--dry-run|--setup-bot|--help|-h" in run_sh

    sched = (ROOT / "setup_mac_scheduler.sh").read_text()
    assert "$PROJECT_DIR/run.sh" in sched


def test_agent_preflight_helper_and_unique_target_groups(monkeypatch):
    import agent
    import yaml

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    groups = [g.strip() for g in cfg["linkedin"]["target_groups"]]
    assert len(groups) == len(set(groups)), "Duplicate URLs found in config.yaml target_groups"

    updates = []

    class _FakeTG:
        def update_progress(self, tid, msg):
            updates.append((tid, msg))

    monkeypatch.setattr(et, "run_preflight", lambda **kw: 0)
    assert agent.preflight_auth_or_notify(_FakeTG(), 42) is True

    updates.clear()
    monkeypatch.setattr(et, "run_preflight", lambda **kw: 2)
    assert agent.preflight_auth_or_notify(_FakeTG(), 42) is False
    assert any("Groups session expired" in msg for _, msg in updates)

    updates.clear()
    monkeypatch.setattr(et, "run_preflight", lambda **kw: 1)
    assert agent.preflight_auth_or_notify(_FakeTG(), 42) is False
    assert any("API token expired" in msg for _, msg in updates)

    # Unexpected preflight error falls back safely without crashing the listener
    def boom(**kw):
        raise RuntimeError("unexpected glitch")

    monkeypatch.setattr(et, "run_preflight", boom)
    assert agent.preflight_auth_or_notify(_FakeTG(), 42) is True

    # Verify reload_env=True and no_refresh=True are passed for long-running daemon safety
    seen_kwargs = {}

    def capture(**kw):
        seen_kwargs.update(kw)
        return 0

    monkeypatch.setattr(et, "run_preflight", capture)
    assert agent.preflight_auth_or_notify(_FakeTG(), 42) is True
    assert seen_kwargs == {"no_refresh": True, "skip_groups": False, "reload_env": True}


def test_reload_env_picks_up_refreshed_token_without_daemon_restart(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("LINKEDIN_ACCESS_TOKEN=fresh-token-123\nPOST_TO_GROUPS=true\n")
    monkeypatch.setattr(et, "ENV_PATH", env_file)
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "stale-expired-token")
    monkeypatch.setenv("POST_TO_GROUPS", "false")

    seen_tokens = []
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: seen_tokens.append(tok) or ("ok", "Guha"))
    monkeypatch.setattr(et, "load_target_groups", lambda: [])

    rc = et.run_preflight(no_refresh=True, skip_groups=False, reload_env=True)
    assert rc == 0
    assert seen_tokens == ["fresh-token-123"]
    assert et.os.environ["LINKEDIN_ACCESS_TOKEN"] == "fresh-token-123"
    assert et.os.environ["POST_TO_GROUPS"] == "true"


def test_listen_callbacks_all_guarded_by_preflight():
    src = (ROOT / "agent.py").read_text()
    listen_section = src[src.index("elif args.listen:"):]
    assert listen_section.count("preflight_auth_or_notify(") >= 6


def _failing_groups(monkeypatch, alerts):
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "good")
    monkeypatch.setenv("POST_TO_GROUPS", "true")
    monkeypatch.setenv("NO_BROWSER", "1")
    for key in ("ALLOW_WALL_ONLY_FALLBACK", "REQUIRE_GROUPS", "GROUPS_VIA_MAC"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("ok", "Guha"))
    monkeypatch.setattr(et, "load_target_groups", lambda: ["https://www.linkedin.com/groups/1/"])
    monkeypatch.setattr(et, "check_groups_session",
                        lambda groups: {"ok": False, "detail": "LinkedIn kept redirecting the feed"})
    monkeypatch.setattr(et, "notify_telegram", lambda msg: alerts.append(msg))


def test_broken_group_session_never_blocks_the_wall_post(monkeypatch):
    alerts = []
    _failing_groups(monkeypatch, alerts)
    assert et.run_preflight(no_refresh=True, skip_groups=False) == 0
    assert alerts and "wall-only" in alerts[0] and "linkedin_groups.py --login" in alerts[0]
    assert "sync_li_at" not in alerts[0]


def test_groups_via_mac_skips_the_group_session_check(monkeypatch):
    alerts = []
    _failing_groups(monkeypatch, alerts)
    monkeypatch.setenv("GROUPS_VIA_MAC", "1")
    monkeypatch.setattr(et, "check_groups_session", lambda groups: pytest.fail("must not open LinkedIn"))
    assert et.run_preflight(no_refresh=True, skip_groups=False) == 0
    assert alerts == []
