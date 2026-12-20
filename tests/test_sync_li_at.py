"""Unit tests for scripts/sync_li_at.py (Playwright -> GitHub Secrets sync)."""

from __future__ import annotations

from types import SimpleNamespace

from scripts import sync_li_at as sync_mod


def test_mask_secret_never_exposes_middle():
    masked = sync_mod.mask_secret("AQEDATestSuperSecretCookieValue1234")
    assert masked.startswith("AQED...")
    assert "SuperSecret" not in masked
    assert sync_mod.mask_secret("short") == "***"


def test_pick_li_at_cookie_prefers_linkedin_domain():
    cookies = [
        {"name": "other", "value": "x", "domain": ".linkedin.com"},
        {"name": "li_at", "value": "fallback-val", "domain": ".example.com"},
        {"name": "li_at", "value": "primary-val", "domain": ".www.linkedin.com"},
    ]
    assert sync_mod.pick_li_at_cookie(cookies) == "primary-val"
    assert sync_mod.pick_li_at_cookie([{"name": "li_at", "value": "   "}]) is None


def test_push_secret_passes_value_via_stdin_not_argv(monkeypatch):
    captured = {}

    def fake_run(cmd, **kw):
        captured["cmd"] = cmd
        captured["input"] = kw.get("input")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(sync_mod.subprocess, "run", fake_run)
    ok, msg = sync_mod.push_secret_to_github("/opt/homebrew/bin/gh", "LI_AT", "AQEDASecretCookie9999", repo="o/r")
    assert ok is True
    assert "AQEDASecretCookie9999" not in " ".join(captured["cmd"])
    assert captured["cmd"] == ["/opt/homebrew/bin/gh", "secret", "set", "LI_AT", "--repo", "o/r"]
    assert captured["input"] == "AQEDASecretCookie9999"
    assert "SecretCookie" not in msg


def test_sync_fails_cleanly_when_gh_not_authenticated(monkeypatch):
    monkeypatch.setattr(sync_mod, "check_gh_ready", lambda: (False, "GitHub CLI is not authenticated"))
    assert sync_mod.sync() == 1


def test_sync_uploads_li_at_and_optional_token_and_triggers_check(monkeypatch, tmp_path):
    monkeypatch.setattr(sync_mod, "check_gh_ready", lambda: (True, "/opt/homebrew/bin/gh"))
    monkeypatch.setattr(sync_mod, "extract_li_at_from_profile", lambda headless=True: (True, "AQEDAFreshCookie9999", "ok"))
    monkeypatch.setattr(sync_mod.ensure_token, "verify_linkedin_token", lambda tok: ("ok", "Guha"))
    env_file = tmp_path / ".env"
    env_file.write_text("LINKEDIN_ACCESS_TOKEN=AQVToken123456789\n")
    monkeypatch.setattr(sync_mod, "ROOT", tmp_path)

    pushed = []
    monkeypatch.setattr(
        sync_mod,
        "push_secret_to_github",
        lambda gh, name, val, repo=None: pushed.append((name, val)) or (True, f"Updated {name}"),
    )
    triggered = []
    monkeypatch.setattr(
        sync_mod,
        "trigger_groups_check",
        lambda gh, repo=None: triggered.append(True) or (True, "Triggered"),
    )

    rc = sync_mod.sync(include_token=True, verify_github=True, dry_run=False)
    assert rc == 0
    assert pushed == [("LI_AT", "AQEDAFreshCookie9999"), ("LINKEDIN_ACCESS_TOKEN", "AQVToken123456789")]
    assert triggered == [True]


def test_sync_dry_run_skips_uploads(monkeypatch):
    monkeypatch.setattr(sync_mod, "check_gh_ready", lambda: (True, "/opt/homebrew/bin/gh"))
    monkeypatch.setattr(sync_mod, "extract_li_at_from_profile", lambda headless=True: (True, "AQEDAFreshCookie9999", "ok"))
    pushed = []
    monkeypatch.setattr(sync_mod, "push_secret_to_github", lambda *a, **kw: pushed.append(a) or (True, "ok"))

    rc = sync_mod.sync(dry_run=True)
    assert rc == 0
    assert pushed == []


def test_sync_recovers_via_interactive_login_when_session_expired(monkeypatch):
    monkeypatch.setattr(sync_mod, "check_gh_ready", lambda: (True, "/opt/homebrew/bin/gh"))
    monkeypatch.setattr(sync_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))

    attempts = iter([
        (False, None, "redirected to login"),
        (True, "AQEDARefreshedCookie8888", "Signed in"),
    ])
    monkeypatch.setattr(sync_mod, "extract_li_at_from_profile", lambda headless=True: next(attempts))
    logins = []
    monkeypatch.setattr(sync_mod.linkedin_groups, "login_interactive", lambda: logins.append(True))
    pushed = []
    monkeypatch.setattr(
        sync_mod,
        "push_secret_to_github",
        lambda gh, name, val, repo=None: pushed.append((name, val)) or (True, "Updated"),
    )

    rc = sync_mod.sync(no_login=False)
    assert rc == 0
    assert logins == [True]
    assert pushed == [("LI_AT", "AQEDARefreshedCookie8888")]


def test_sync_fails_fast_when_expired_and_no_login(monkeypatch):
    alerts = []
    monkeypatch.setattr(sync_mod, "check_gh_ready", lambda: (True, "/opt/homebrew/bin/gh"))
    monkeypatch.setattr(sync_mod, "extract_li_at_from_profile", lambda headless=True: (False, None, "expired"))
    monkeypatch.setattr(sync_mod.ensure_token, "notify_telegram", lambda msg: alerts.append(msg))
    assert sync_mod.sync(no_login=True) == 2
    assert alerts and "auto-sync" in alerts[0]


def test_check_gh_ready_uses_active_account_api(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return SimpleNamespace(returncode=0, stdout="guhandelta\n", stderr="")

    monkeypatch.setattr(sync_mod.subprocess, "run", fake_run)
    ok, gh = sync_mod.check_gh_ready("/opt/homebrew/bin/gh")
    assert ok is True and gh == "/opt/homebrew/bin/gh"
    assert seen["cmd"] == ["/opt/homebrew/bin/gh", "api", "user", "--jq", ".login"]
