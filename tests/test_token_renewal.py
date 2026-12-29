"""The 60-day LinkedIn token: reminders before expiry, clear steps, and one-command renewal."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import ensure_token as et
from scripts import renew_linkedin_token as rt

ROOT = Path(et.__file__).parent


def _token_ok(monkeypatch, alerts, expires_in_days=None):
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "good")
    monkeypatch.setenv("POST_TO_GROUPS", "false")
    if expires_in_days is None:
        monkeypatch.delenv("LINKEDIN_TOKEN_EXPIRES_AT", raising=False)
    else:
        monkeypatch.setenv("LINKEDIN_TOKEN_EXPIRES_AT", str(int(time.time() + expires_in_days * 86400)))
    monkeypatch.setattr(et, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("ok", "Guha"))
    monkeypatch.setattr(et, "notify_telegram", alerts.append)


def test_reminder_on_telegram_five_days_before_expiry(monkeypatch):
    alerts = []
    _token_ok(monkeypatch, alerts, expires_in_days=3.5)
    assert et.run_preflight(no_refresh=True) == 0
    assert len(alerts) == 1
    assert "expires on" in alerts[0] and "in 3 days" in alerts[0]
    assert "scripts/renew_linkedin_token.py" in alerts[0]


def test_no_reminder_when_far_from_expiry_or_unknown(monkeypatch):
    alerts = []
    _token_ok(monkeypatch, alerts, expires_in_days=30)
    assert et.run_preflight(no_refresh=True) == 0
    _token_ok(monkeypatch, alerts, expires_in_days=None)
    monkeypatch.setenv("LINKEDIN_TOKEN_EXPIRES_AT", "")  # GitHub variable not set yet
    assert et.run_preflight(no_refresh=True) == 0
    assert alerts == []


def test_expired_token_message_lists_each_command_with_what_it_does(monkeypatch):
    alerts = []
    _token_ok(monkeypatch, alerts)
    monkeypatch.setenv("NO_BROWSER", "1")
    monkeypatch.setattr(et, "verify_linkedin_token", lambda tok: ("invalid", "LinkedIn rejected token (HTTP 401)."))
    assert et.run_preflight(no_refresh=True) == 1
    msg = alerts[0]
    assert "60 days" in msg
    for cmd, why in [("cd ~/Projects/", "Goes to the agent's folder"),
                     ("git pull", "latest agent code"),
                     ("./.venv/bin/python scripts/renew_linkedin_token.py", "copies it to GitHub")]:
        assert cmd in msg and why in msg
    assert msg.index("cd ~") < msg.index("git pull") < msg.index("renew_linkedin_token")


def test_workflow_gives_the_preflight_the_expiry_date():
    wf = (ROOT / ".github/workflows/daily-post.yml").read_text()
    assert "LINKEDIN_TOKEN_EXPIRES_AT: ${{ vars.LINKEDIN_TOKEN_EXPIRES_AT }}" in wf


def test_linkedin_auth_saves_the_expiry_date():
    text = (ROOT / "linkedin_auth.py").read_text()
    assert 'set_key(str(ENV), "LINKEDIN_TOKEN_EXPIRES_AT"' in text


# ---------------------------------------------------------------- renew_linkedin_token.py

def _renew_env(monkeypatch, tmp_path, token_status="ok", login_ok=True):
    env = tmp_path / ".env"
    expires = str(int(time.time()) + 60 * 86400)
    env.write_text(f"LINKEDIN_ACCESS_TOKEN=newtok\nLINKEDIN_TOKEN_EXPIRES_AT={expires}\n")
    monkeypatch.setattr(rt, "ENV_PATH", env)
    monkeypatch.setattr(rt, "check_gh_ready", lambda: (True, "/bin/gh"))
    calls = {"login": 0, "secrets": [], "vars": [], "tg": []}

    def login():
        calls["login"] += 1
        return login_ok

    monkeypatch.setattr(rt, "run_login", login)
    monkeypatch.setattr(rt.ensure_token, "verify_linkedin_token", lambda tok: (token_status, "Guha"))
    monkeypatch.setattr(rt, "push_secret_to_github",
                        lambda gh, name, value: calls["secrets"].append((name, value)) or (True, "ok"))
    monkeypatch.setattr(rt, "set_github_variable",
                        lambda gh, name, value: calls["vars"].append((name, value)) or (True, "ok"))
    monkeypatch.setattr(rt.ensure_token, "notify_telegram", calls["tg"].append)
    return calls, expires


def test_renew_signs_in_and_uploads_token_and_expiry(monkeypatch, tmp_path):
    calls, expires = _renew_env(monkeypatch, tmp_path)
    assert rt.main([]) == 0
    assert calls["login"] == 1
    assert calls["secrets"] == [("LINKEDIN_ACCESS_TOKEN", "newtok")]
    assert calls["vars"] == [("LINKEDIN_TOKEN_EXPIRES_AT", expires)]
    assert calls["tg"] and "renewed" in calls["tg"][0]


def test_renew_no_login_skips_the_browser(monkeypatch, tmp_path):
    calls, _ = _renew_env(monkeypatch, tmp_path)
    assert rt.main(["--no-login"]) == 0
    assert calls["login"] == 0 and calls["secrets"]


def test_renew_never_uploads_a_token_linkedin_rejects(monkeypatch, tmp_path):
    calls, _ = _renew_env(monkeypatch, tmp_path, token_status="invalid")
    assert rt.main([]) == 1
    assert calls["secrets"] == [] and calls["vars"] == []


def test_renew_stops_when_sign_in_fails(monkeypatch, tmp_path):
    calls, _ = _renew_env(monkeypatch, tmp_path, login_ok=False)
    assert rt.main([]) == 1
    assert calls["secrets"] == []


def test_set_github_variable_uses_gh_variable_set(monkeypatch):
    seen = []
    monkeypatch.setattr(rt.subprocess, "run",
                        lambda cmd, **kw: seen.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    ok, _ = rt.set_github_variable("/bin/gh", "LINKEDIN_TOKEN_EXPIRES_AT", "123")
    assert ok and seen[0] == ["/bin/gh", "variable", "set", "LINKEDIN_TOKEN_EXPIRES_AT", "--body", "123"]
