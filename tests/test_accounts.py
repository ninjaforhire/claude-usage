"""Tests for accounts.py — store layer, token refresh, usage fetch, presentation."""

from __future__ import annotations

import datetime as dt
import io
import json
import stat
import subprocess
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import accounts
import pytest


def _acct(email="a@b.com"):
    return {
        "email": email,
        "plan": "max_20x",
        "billing_day": 11,
        "oauth": {
            "access_token": "at",
            "refresh_token": "rt",
            "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
        },
        "last_usage": None,
    }


# ── Task 1: Store layer ──────────────────────────────────────────────────────


def test_store_round_trip(tmp_path):
    path = tmp_path / "usage_accounts.json"
    accounts.save_store({"accounts": [_acct()]}, path=path)
    loaded = accounts.load_store(path=path)
    assert loaded["accounts"][0]["email"] == "a@b.com"


def test_store_file_mode_600(tmp_path):
    path = tmp_path / "usage_accounts.json"
    accounts.save_store({"accounts": []}, path=path)
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600


def test_load_missing_store_returns_empty(tmp_path):
    assert accounts.load_store(path=tmp_path / "nope.json") == {"accounts": []}


# ── Keychain slot resolver ───────────────────────────────────────────────────


def _slot_payload(
    access_token: str = "present",
    refresh_token: str = "present",
    expires_at: int | None = None,
) -> str:
    """Return a non-secret synthetic Claude Code keychain payload."""
    if expires_at is None:
        expires_at = int(
            (datetime.now(timezone.utc) + timedelta(hours=1)).timestamp() * 1000
        )
    return json.dumps(
        {
            "claudeAiOauth": {
                "accessToken": access_token,
                "refreshToken": refresh_token,
                "expiresAt": expires_at,
            }
        }
    )


def _slot_result(args: list[str], payload: str) -> subprocess.CompletedProcess[str]:
    """Build a completed synthetic keychain subprocess result."""
    return subprocess.CompletedProcess(
        args=args, returncode=0, stdout=payload, stderr=""
    )


def _isolate_keychain_store(monkeypatch, tmp_path) -> None:
    """Redirect resolver cache persistence away from the real account store."""
    monkeypatch.setattr(accounts, "STORE_PATH", tmp_path / "usage_accounts.json")
    monkeypatch.setattr(accounts, "LOCK_PATH", tmp_path / "usage_accounts.lock")
    monkeypatch.setattr(accounts, "_RESOLVED_KEYCHAIN_SLOT", None)


def test_returns_none_for_empty_token_payload() -> None:
    """The observed empty bare-entry payload is never treated as credentials."""
    payload = _slot_payload(access_token="", refresh_token="", expires_at=0)
    with patch(
        "accounts.subprocess.run",
        autospec=True,
        return_value=_slot_result([], payload),
    ) as run:
        assert accounts.read_keychain_slot(accounts.KEYCHAIN_SERVICE) is None

    assert run.call_args.kwargs["timeout"] == 10


def test_skips_empty_entry_and_selects_valid_one(monkeypatch, tmp_path) -> None:
    """A valid suffixed service wins after an empty bare entry is rejected."""
    _isolate_keychain_store(monkeypatch, tmp_path)
    suffixed = f"{accounts.KEYCHAIN_SERVICE}-1234abcd"
    monkeypatch.setattr(
        accounts, "list_keychain_slots", lambda: [accounts.KEYCHAIN_SERVICE, suffixed]
    )
    payloads = {
        accounts.KEYCHAIN_SERVICE: _slot_payload("", "", 0),
        suffixed: _slot_payload(),
    }

    def run(args, **kwargs):
        assert kwargs["timeout"] == 10
        return _slot_result(args, payloads[args[3]])

    with patch("accounts.subprocess.run", autospec=True, side_effect=run):
        resolved = accounts.resolve_keychain_slot()

    assert resolved is not None
    assert resolved[0] == suffixed


def test_raises_typed_error_when_no_entry_usable(monkeypatch, tmp_path) -> None:
    """No usable entry produces a count-carrying failure, never empty OAuth."""
    _isolate_keychain_store(monkeypatch, tmp_path)
    monkeypatch.setattr(
        accounts, "list_keychain_slots", lambda: [accounts.KEYCHAIN_SERVICE]
    )
    with patch(
        "accounts.subprocess.run",
        autospec=True,
        return_value=_slot_result([], _slot_payload("", "", 0)),
    ):
        with pytest.raises(accounts.NoKeychainCredentials) as caught:
            accounts.resolve_keychain_slot()

    assert caught.value.scanned == 1
    assert caught.value.empty_rejected == 1


def test_prefers_live_token_over_expired_one(monkeypatch, tmp_path) -> None:
    """A later live access token beats an earlier refresh-only candidate."""
    _isolate_keychain_store(monkeypatch, tmp_path)
    expired = f"{accounts.KEYCHAIN_SERVICE}-11111111"
    live = f"{accounts.KEYCHAIN_SERVICE}-22222222"
    monkeypatch.setattr(accounts, "list_keychain_slots", lambda: [expired, live])
    payloads = {
        expired: _slot_payload(expires_at=1),
        live: _slot_payload(),
    }

    def run(args, **kwargs):
        assert kwargs["timeout"] == 10
        return _slot_result(args, payloads[args[3]])

    with patch("accounts.subprocess.run", autospec=True, side_effect=run) as run_mock:
        resolved = accounts.resolve_keychain_slot()

    assert resolved is not None
    assert resolved[0] == live
    assert run_mock.call_count == 2


def test_resolution_short_circuits_on_first_success(monkeypatch, tmp_path) -> None:
    """A cold resolver stops after the first live candidate instead of fan-out."""
    _isolate_keychain_store(monkeypatch, tmp_path)
    first = f"{accounts.KEYCHAIN_SERVICE}-33333333"
    later = f"{accounts.KEYCHAIN_SERVICE}-44444444"
    monkeypatch.setattr(accounts, "list_keychain_slots", lambda: [first, later])
    calls: list[str] = []

    def run(args, **kwargs):
        assert kwargs["timeout"] == 10
        calls.append(args[3])
        return _slot_result(args, _slot_payload())

    with patch("accounts.subprocess.run", autospec=True, side_effect=run):
        resolved = accounts.resolve_keychain_slot()

    assert resolved is not None
    assert resolved[0] == first
    assert calls == [first]


def test_unparseable_secret_is_skipped_not_fatal() -> None:
    """Malformed keychain text rejects only that entry without surfacing JSON errors."""
    with patch(
        "accounts.subprocess.run",
        autospec=True,
        return_value=_slot_result([], "not-json"),
    ):
        assert accounts.read_keychain_slot(accounts.KEYCHAIN_SERVICE) is None


def test_expired_access_token_with_valid_refresh_is_accepted(
    monkeypatch, tmp_path
) -> None:
    """An expired access token remains a valid resolver fallback when refresh exists."""
    _isolate_keychain_store(monkeypatch, tmp_path)
    slot = f"{accounts.KEYCHAIN_SERVICE}-55555555"
    monkeypatch.setattr(accounts, "list_keychain_slots", lambda: [slot])
    with patch(
        "accounts.subprocess.run",
        autospec=True,
        return_value=_slot_result([], _slot_payload(expires_at=1)),
    ):
        resolved = accounts.resolve_keychain_slot()

    assert resolved is not None
    assert resolved[0] == slot


def _credentials_file_payload(
    access_token: str = "file-access-placeholder",
    refresh_token: str = "file-refresh-placeholder",
    expires_at: int | None = None,
) -> str:
    """Return a synthetic file-store payload with no real credential material."""
    if expires_at is None:
        expires_at = int(
            (datetime.now(timezone.utc) + timedelta(hours=1)).timestamp() * 1000
        )
    return json.dumps(
        {
            "claudeAiOauth": {
                "accessToken": access_token,
                "refreshToken": refresh_token,
                "expiresAt": expires_at,
                "subscriptionType": "max",
            }
        }
    )


def test_credentials_file_missing_returns_none(tmp_path: Path) -> None:
    """A missing live file is a safe fallback condition."""
    assert accounts.read_credentials_file(tmp_path / "missing.json") is None


def test_credentials_file_with_empty_tokens_returns_none(tmp_path: Path) -> None:
    """Empty file tokens never become half-usable OAuth credentials."""
    path = tmp_path / "credentials.json"
    path.write_text(_credentials_file_payload("", ""), encoding="utf-8")
    assert accounts.read_credentials_file(path) is None


def test_credentials_file_unparseable_is_skipped_not_fatal(tmp_path: Path) -> None:
    """Malformed file JSON does not prevent the legacy fallback."""
    path = tmp_path / "credentials.json"
    path.write_text("not-json", encoding="utf-8")
    assert accounts.read_credentials_file(path) is None


def test_file_source_preferred_over_keychain(monkeypatch, tmp_path: Path) -> None:
    """The live file short-circuits all keychain slot reads."""
    path = tmp_path / "credentials.json"
    path.write_text(_credentials_file_payload(), encoding="utf-8")
    monkeypatch.setattr(accounts, "CREDENTIALS_PATH", path)
    with patch.object(accounts, "resolve_keychain_slot") as resolve:
        oauth = accounts.keychain_oauth()

    resolve.assert_not_called()
    assert oauth["access_token"] == "file-access-placeholder"


def test_falls_back_to_keychain_when_file_absent(monkeypatch, tmp_path: Path) -> None:
    """Legacy slots remain available when the live file has not been created."""
    monkeypatch.setattr(accounts, "CREDENTIALS_PATH", tmp_path / "missing.json")
    expected = {
        "access_token": "keychain-access-placeholder",
        "refresh_token": "keychain-refresh-placeholder",
        "expires_at": "2099-01-01T00:00:00Z",
    }
    with patch.object(
        accounts,
        "resolve_keychain_slot",
        return_value=(accounts.KEYCHAIN_SERVICE, expected),
    ) as resolve:
        assert accounts.keychain_oauth() == expected

    resolve.assert_called_once_with()


def test_raises_typed_error_naming_both_sources_when_all_fail(
    monkeypatch, tmp_path: Path
) -> None:
    """The terminal diagnostic preserves both file and keychain failure causes."""
    monkeypatch.setattr(accounts, "CREDENTIALS_PATH", tmp_path / "missing.json")
    with patch.object(
        accounts,
        "resolve_keychain_slot",
        side_effect=accounts.NoUsableCredentials.keychain(45, 45),
    ):
        with pytest.raises(accounts.NoUsableCredentials) as caught:
            accounts.keychain_oauth()

    assert "credentials-file: missing" in str(caught.value)
    assert "keychain: scanned=45, empty_rejected=45" in str(caught.value)


def test_config_dir_sources_absent_without_env() -> None:
    """Default sessions keep the ~/.claude chain untouched."""
    assert accounts.config_dir_credential_sources() is None


def test_config_dir_sources_match_claude_code_slot_hash(monkeypatch) -> None:
    """The slot suffix is the first 8 hex of sha256 over the raw dir string."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/profiles/orca-1/home")
    path, slot = accounts.config_dir_credential_sources()
    assert path == Path("/profiles/orca-1/home/.credentials.json")
    assert slot == "Claude Code-credentials-05b54fc0"


def test_config_dir_file_beats_stale_default_file(monkeypatch, tmp_path: Path) -> None:
    """A /login under CLAUDE_CONFIG_DIR wins over a revoked ~/.claude file."""
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / ".credentials.json").write_text(
        _credentials_file_payload(access_token="session-access-placeholder"),
        encoding="utf-8",
    )
    default = tmp_path / "default.json"
    default.write_text(_credentials_file_payload(), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile))
    monkeypatch.setattr(accounts, "CREDENTIALS_PATH", default)
    with patch.object(accounts, "resolve_keychain_slot") as resolve:
        oauth = accounts.keychain_oauth()

    resolve.assert_not_called()
    assert oauth["access_token"] == "session-access-placeholder"


def test_config_dir_slot_read_when_profile_file_absent(
    monkeypatch, tmp_path: Path
) -> None:
    """Keychain-backed profiles resolve through their hashed slot."""
    profile = tmp_path / "profile"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile))
    monkeypatch.setattr(accounts, "CREDENTIALS_PATH", tmp_path / "default.json")
    expected = {
        "access_token": "slot-access-placeholder",
        "refresh_token": "slot-refresh-placeholder",
        "expires_at": "2099-01-01T00:00:00Z",
    }
    _, slot = accounts.config_dir_credential_sources()
    with patch.object(
        accounts, "_read_keychain_slot_with_reason", return_value=(expected, "usable")
    ) as read_slot, patch.object(accounts, "resolve_keychain_slot") as resolve:
        assert accounts.keychain_oauth() == expected

    read_slot.assert_called_once_with(slot)
    resolve.assert_not_called()


def test_config_dir_unusable_falls_back_to_default_chain(
    monkeypatch, tmp_path: Path
) -> None:
    """An empty profile store does not block the legacy file + slot chain."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "profile"))
    default = tmp_path / "default.json"
    default.write_text(_credentials_file_payload(), encoding="utf-8")
    monkeypatch.setattr(accounts, "CREDENTIALS_PATH", default)
    with patch.object(
        accounts, "_read_keychain_slot_with_reason", return_value=(None, "read-failed")
    ):
        oauth = accounts.keychain_oauth()

    assert oauth["access_token"] == "file-access-placeholder"


def test_recorded_owner_beats_is_main_for_attribution(tmp_path: Path) -> None:
    """A fable-next switch directs live credentials to the non-main account."""
    store = {
        "keychain_owner": "secondary@example.com",
        "accounts": [
            {"email": "main@example.com", "is_main": True},
            {"email": "secondary@example.com", "is_main": False},
        ],
    }
    assert not accounts._is_credentials_owner(
        {"email": "main@example.com", "is_main": True}, store
    )
    assert accounts._is_credentials_owner(
        {"email": "secondary@example.com", "is_main": False}, store
    )

    main = _acct("main@example.com")
    main["is_main"] = True
    secondary = _acct("secondary@example.com")
    secondary["is_main"] = False
    path = tmp_path / "accounts.json"
    accounts.save_store(
        {"keychain_owner": "secondary@example.com", "accounts": [main, secondary]},
        path=path,
    )
    live_oauth = {
        "access_token": "live-access-placeholder",
        "refresh_token": "live-refresh-placeholder",
        "expires_at": "2099-01-01T00:00:00Z",
    }
    with patch.object(accounts, "fetch_usage", return_value=USAGE_RESPONSE) as fetch:
        result = accounts._fetch_all_usage_locked(
            path, force=True, credentials=live_oauth
        )

    assert fetch.call_args.args[0] == live_oauth
    by_email = {item["email"]: item for item in result}
    assert by_email["secondary@example.com"]["oauth"]["access_token"] == "at"


def test_auth_error_retains_underlying_detail() -> None:
    """The display-safe refresh failure retains its raw diagnostic separately."""
    account = _acct()
    error = urllib.error.HTTPError(accounts.TOKEN_URL, 400, "Bad Request", None, None)
    accounts._record_auth_error(account, error, datetime.now(timezone.utc))

    usage = account["last_usage"]
    assert usage["error"].startswith("Saved token copy is stale")
    assert "/login only if" in usage["error"]
    assert usage["error_detail"] == "HTTP Error 400: Bad Request"


def test_upsert_replaces_by_email(tmp_path):
    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_acct()]}, path=path)
    newer = _acct()
    newer["billing_day"] = 25
    accounts.upsert_account(newer, path=path)
    store = accounts.load_store(path=path)
    assert len(store["accounts"]) == 1
    assert store["accounts"][0]["billing_day"] == 25


# ── Task 2: Token refresh + usage fetch ─────────────────────────────────────


def _expired_acct():
    a = _acct()
    a["oauth"]["expires_at"] = "2020-01-01T00:00:00Z"
    return a


USAGE_RESPONSE = {
    "five_hour": {"utilization": 42.0, "resets_at": "2026-06-12T19:00:00Z"},
    "seven_day": {"utilization": 17.0, "resets_at": "2026-06-15T07:00:00Z"},
}


def test_fetch_refreshes_expired_token(tmp_path):
    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_expired_acct()]}, path=path)
    with patch.object(accounts, "_post_json") as post, patch.object(
        accounts, "_get_json"
    ) as get:
        post.return_value = {
            "access_token": "new_at",
            "refresh_token": "new_rt",
            "expires_in": 3600,
        }
        get.return_value = USAGE_RESPONSE
        result = accounts.fetch_all_usage(path=path)
    store = accounts.load_store(path=path)
    assert store["accounts"][0]["oauth"]["access_token"] == "new_at"
    assert store["accounts"][0]["oauth"]["refresh_token"] == "new_rt"
    assert result[0]["last_usage"]["five_hour"]["utilization"] == 42.0
    assert result[0]["last_usage"]["error"] is None


def test_fetch_skips_refresh_when_token_fresh(tmp_path):
    path = tmp_path / "s.json"
    a = _acct()
    a["oauth"]["expires_at"] = (
        datetime.now(timezone.utc) + timedelta(hours=1)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    accounts.save_store({"accounts": [a]}, path=path)
    with patch.object(accounts, "_post_json") as post, patch.object(
        accounts, "_get_json"
    ) as get:
        get.return_value = USAGE_RESPONSE
        accounts.fetch_all_usage(path=path)
    post.assert_not_called()


def test_refresh_failure_grays_account_not_others(tmp_path):
    """Refresh AND usage fetch both fail -> that account grays; others fine."""
    path = tmp_path / "s.json"
    bad = _expired_acct()
    bad["oauth"]["access_token"] = "dead_at"
    good = _acct("good@b.com")
    good["oauth"]["expires_at"] = (
        datetime.now(timezone.utc) + timedelta(hours=1)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    accounts.save_store({"accounts": [bad, good]}, path=path)

    def fake_get(url, headers, timeout=10):
        if "dead_at" in headers.get("Authorization", ""):
            raise OSError("invalid token")
        return USAGE_RESPONSE

    with patch.object(
        accounts, "keychain_oauth", side_effect=OSError("no keychain")
    ), patch.object(accounts, "_post_json", side_effect=OSError("401")), patch.object(
        accounts, "_get_json", side_effect=fake_get
    ):
        result = accounts.fetch_all_usage(path=path)
    by_email = {r["email"]: r for r in result}
    assert by_email["a@b.com"]["last_usage"]["error"]
    assert by_email["good@b.com"]["last_usage"]["error"] is None


def test_stale_refresh_but_valid_access_token_still_fetches(tmp_path):
    """Refresh endpoint failing (429/dead) must not gray an account whose
    access token still works."""
    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_expired_acct()]}, path=path)
    with patch.object(
        accounts, "keychain_oauth", side_effect=OSError("no keychain")
    ), patch.object(accounts, "_post_json", side_effect=OSError("429")), patch.object(
        accounts, "_get_json", return_value=USAGE_RESPONSE
    ):
        result = accounts.fetch_all_usage(path=path)
    assert result[0]["last_usage"]["error"] is None
    assert result[0]["last_usage"]["five_hour"]["utilization"] == 42.0


def test_rotated_tokens_persist_when_usage_fetch_fails(tmp_path):
    """Refresh succeeds (tokens rotated) but usage fetch fails — rotated
    tokens MUST be on disk (refresh tokens may be single-use) and the
    account must carry an error."""
    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_expired_acct()]}, path=path)
    with patch.object(accounts, "_post_json") as post, patch.object(
        accounts, "_get_json", side_effect=OSError("network down")
    ):
        post.return_value = {
            "access_token": "new_at",
            "refresh_token": "new_rt",
            "expires_in": 3600,
        }
        result = accounts.fetch_all_usage(path=path)
    store = accounts.load_store(path=path)
    assert store["accounts"][0]["oauth"]["access_token"] == "new_at"
    assert store["accounts"][0]["oauth"]["refresh_token"] == "new_rt"
    assert result[0]["last_usage"]["error"]


def test_malformed_usage_response_grays_account(tmp_path):
    path = tmp_path / "s.json"
    a = _acct()
    a["oauth"]["expires_at"] = (
        datetime.now(timezone.utc) + timedelta(hours=1)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    accounts.save_store({"accounts": [a]}, path=path)
    with patch.object(accounts, "_get_json", return_value={}):
        result = accounts.fetch_all_usage(path=path)
    assert result[0]["last_usage"]["error"]


def test_invalid_grant_refresh_is_loud_auth_failure_with_cached_windows(tmp_path):
    path = tmp_path / "s.json"
    account = _expired_acct()
    account["last_usage"] = {
        "five_hour": {"utilization": 20, "resets_at": "2026-07-25T22:59:59+00:00"},
        "seven_day": {"utilization": 40, "resets_at": "2026-07-25T22:59:59+00:00"},
        "fable": {"utilization": 80, "resets_at": "2026-07-25T22:59:59+00:00"},
        "fetched_at": "2026-07-25T20:00:00Z",
        "error": None,
    }
    accounts.save_store({"accounts": [account]}, path=path)
    error = urllib.error.HTTPError(
        accounts.TOKEN_URL,
        400,
        "Bad Request",
        None,
        io.BytesIO(b'{"error":{"message":"invalid_grant"}}'),
    )
    with patch.object(
        accounts, "keychain_oauth", side_effect=OSError("no keychain")
    ), patch.object(accounts, "_post_json", side_effect=error):
        result = accounts.fetch_all_usage(path=path)[0]
    usage = result["last_usage"]
    assert usage["error_kind"] == "stale_copy"
    assert usage["needs_relogin"] is False
    assert usage["fable"]["utilization"] == 80


def _invalid_grant() -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        accounts.TOKEN_URL,
        400,
        "Bad Request",
        None,
        io.BytesIO(b'{"error":{"message":"invalid_grant"}}'),
    )


def test_rejected_copy_falls_back_to_live_session_without_refreshing(tmp_path):
    """Another session's live access token supplies usage; our copy is untouched."""
    path = tmp_path / "s.json"
    account = _expired_acct()
    stored_oauth = dict(account["oauth"])
    accounts.save_store({"accounts": [account]}, path=path)
    live = {"access_token": "live-at", "refresh_token": "live-rt", "expires_at": "x"}
    usage = {"five_hour": {"utilization": 10}, "seven_day": {"utilization": 30}}
    with patch.object(
        accounts, "keychain_oauth", side_effect=OSError("no keychain")
    ), patch.object(accounts, "_post_json", side_effect=_invalid_grant()), patch.object(
        accounts, "live_session_credentials", return_value={account["email"]: live}
    ), patch.object(
        accounts, "fetch_usage", return_value=usage
    ) as fetch:
        result = accounts.fetch_all_usage(path=path)[0]

    fetch.assert_called_once_with(live)
    assert result["last_usage"]["error"] is None
    assert result["last_usage"]["seven_day"] == {"utilization": 30}
    assert result["oauth"] == stored_oauth


def test_live_session_credentials_maps_emails_and_skips_expired(
    monkeypatch, tmp_path: Path, real_live_session_scan
) -> None:
    """Each store is read once; expired or duplicate tokens never hit the API."""
    monkeypatch.setattr(accounts, "CREDENTIALS_PATH", tmp_path / "missing.json")
    monkeypatch.setattr(accounts, "list_keychain_slots", lambda: ["s1", "s2", "s3"])
    future = "2099-01-01T00:00:00Z"
    by_slot = {
        "s1": {"access_token": "a1", "refresh_token": "r", "expires_at": future},
        "s2": {"access_token": "a1", "refresh_token": "r", "expires_at": future},
        "s3": {
            "access_token": "a3",
            "refresh_token": "r",
            "expires_at": "2000-01-01T00:00:00Z",
        },
    }
    monkeypatch.setattr(
        accounts,
        "_read_keychain_slot_with_reason",
        lambda name: (by_slot[name], "usable"),
    )
    with patch.object(
        accounts, "fetch_profile_email", return_value="andrew@mightyphotobooths.com"
    ) as email:
        found = accounts.live_session_credentials()

    email.assert_called_once()
    assert found == {"andrew@mightyphotobooths.com": by_slot["s1"]}


# ── Task 3: Color ramp, billing countdown, public_view ───────────────────────


def test_color_ramp_boundaries():
    assert accounts.remaining_color(60)[0] == "#39ff6e"  # neon green
    assert accounts.remaining_color(59)[0] == "#ffe23d"  # yellow
    assert accounts.remaining_color(35)[0] == "#ffe23d"
    assert accounts.remaining_color(34)[0] == "#ff9433"  # orange
    assert accounts.remaining_color(15)[0] == "#ff9433"
    assert accounts.remaining_color(14)[0] == "#ff3b3b"  # red


def test_days_until_renewal_same_month():
    today = dt.date(2026, 6, 12)
    assert accounts.days_until_renewal(20, today=today) == 8


def test_days_until_renewal_today_is_zero():
    today = dt.date(2026, 6, 12)
    assert accounts.days_until_renewal(12, today=today) == 0


def test_days_until_renewal_rolls_to_next_month():
    today = dt.date(2026, 6, 12)
    assert accounts.days_until_renewal(5, today=today) == 23  # Jul 5


def test_days_until_renewal_clamps_short_month():
    today = dt.date(2026, 2, 1)
    assert accounts.days_until_renewal(31, today=today) == 27  # Feb 28


def test_public_view_strips_oauth(tmp_path):
    acct = _acct()
    acct["last_usage"] = {
        "five_hour": {"utilization": 40.0, "resets_at": "2026-06-12T19:00:00Z"},
        "seven_day": {"utilization": 10.0, "resets_at": "2026-06-15T07:00:00Z"},
        "fetched_at": "2026-06-12T14:00:00Z",
        "error": None,
    }
    views = accounts.public_view([acct])
    assert len(views) == 1
    assert "oauth" not in views[0]
    assert views[0]["windows"]["five_hour"]["remaining_pct"] == 60
    assert views[0]["windows"]["five_hour"]["color_hi"] == "#39ff6e"


def test_public_view_remaining_is_int():
    acct = _acct()
    acct["last_usage"] = {
        "five_hour": {"utilization": 59.0, "resets_at": "2026-06-12T19:00:00Z"},
        "seven_day": {"utilization": 11.0, "resets_at": "2026-06-15T07:00:00Z"},
        "fetched_at": "2026-06-12T14:00:00Z",
        "error": None,
    }
    views = accounts.public_view([acct])
    assert isinstance(views[0]["windows"]["five_hour"]["remaining_pct"], int)
    assert views[0]["windows"]["five_hour"]["remaining_pct"] == 41


def test_401_on_fresh_token_forces_refresh_and_retries(tmp_path):
    """Access token invalidated before expires_at (rotated elsewhere) — one forced refresh."""
    import urllib.error

    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_acct()]}, path=path)
    calls = {"n": 0}

    def fake_get(url, headers, timeout=10):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(url, 401, "Unauthorized", None, None)
        return USAGE_RESPONSE

    with patch.object(
        accounts, "keychain_oauth", side_effect=OSError("no keychain")
    ), patch.object(accounts, "_get_json", side_effect=fake_get), patch.object(
        accounts, "_post_json"
    ) as post:
        post.return_value = {
            "access_token": "new_at",
            "refresh_token": "new_rt",
            "expires_in": 3600,
        }
        result = accounts.fetch_all_usage(path=path)
    assert post.call_count == 1
    assert calls["n"] == 2
    assert result[0]["last_usage"]["error"] is None
    store = accounts.load_store(path=path)
    assert store["accounts"][0]["oauth"]["access_token"] == "new_at"


# ── update_oauth: re-capture must preserve billing history ───────────────────


def _full_acct(email="x@y.com"):
    return {
        "email": email,
        "plan": "max_20x",
        "billing_day": 12,
        "oauth": {
            "access_token": "old",
            "refresh_token": "oldr",
            "expires_at": "2020-01-01T00:00:00Z",
        },
        "last_usage": {"error": "HTTP Error 400: Bad Request"},
        "is_main": False,
        "monthly_cost": 213.2,
        "charges": [{"date": "2026-06-11", "amount": 213.2}],
        "subscription_intervals": [{"start": "2026-06-11", "end": None}],
    }


def test_update_oauth_preserves_billing_history(tmp_path):
    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_full_acct()]}, path=path)
    fresh = {
        "access_token": "new",
        "refresh_token": "newr",
        "expires_at": "2099-01-01T00:00:00Z",
    }
    usage = {
        "five_hour": {"utilization": 3.0, "resets_at": "2099"},
        "seven_day": {"utilization": 9.0, "resets_at": "2099"},
    }
    assert accounts.update_oauth("x@y.com", fresh, usage, path=path) is True
    a = accounts.load_store(path=path)["accounts"][0]
    assert a["oauth"]["access_token"] == "new"
    assert a["charges"][0]["amount"] == 213.2
    assert a["subscription_intervals"][0]["start"] == "2026-06-11"
    assert a["billing_day"] == 12 and a["monthly_cost"] == 213.2
    assert a["last_usage"]["error"] is None


def test_update_oauth_without_usage_keeps_prior_usage(tmp_path):
    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_full_acct()]}, path=path)
    fresh = {
        "access_token": "new",
        "refresh_token": "newr",
        "expires_at": "2099-01-01T00:00:00Z",
    }
    assert accounts.update_oauth("x@y.com", fresh, None, path=path) is True
    a = accounts.load_store(path=path)["accounts"][0]
    assert a["oauth"]["access_token"] == "new"
    assert a["last_usage"] == {"error": "HTTP Error 400: Bad Request"}


def test_update_oauth_unknown_email_returns_false(tmp_path):
    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_full_acct()]}, path=path)
    assert accounts.update_oauth("ghost@nope.com", {}, None, path=path) is False


class TestUsageCooldowns(unittest.TestCase):
    """Regression coverage for server-directed usage API cooldowns."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tmpdir.name) / "accounts.json"
        self.http_errors = []

    def tearDown(self):
        for error in self.http_errors:
            error.close()
        self.tmpdir.cleanup()

    def _http_error(self, code, body, retry_after=None):
        headers = {}
        if retry_after is not None:
            headers["Retry-After"] = str(retry_after)
        error = urllib.error.HTTPError(
            accounts.USAGE_URL,
            code,
            "usage error",
            headers,
            io.BytesIO(json.dumps(body).encode()),
        )
        self.http_errors.append(error)
        return error

    @staticmethod
    def _cached_account():
        acct = _acct()
        acct["last_usage"] = {
            **USAGE_RESPONSE,
            "fetched_at": "2026-07-12T12:00:00Z",
            "error": None,
        }
        return acct

    def _fetch_with_usage(self, account, side_effect):
        accounts.save_store({"accounts": [account]}, path=self.path)
        usage_patch = (
            patch.object(accounts, "fetch_usage", side_effect=side_effect)
            if isinstance(side_effect, Exception)
            else patch.object(accounts, "fetch_usage", return_value=side_effect)
        )
        with patch.object(
            accounts, "keychain_oauth", side_effect=OSError("no keychain")
        ), usage_patch:
            return accounts.fetch_all_usage(path=self.path)[0]

    def assert_retry_delay(self, usage, expected_seconds):
        fetched = datetime.strptime(usage["fetched_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        retry = datetime.strptime(usage["retry_until"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
        self.assertAlmostEqual(
            (retry - fetched).total_seconds(), expected_seconds, delta=1
        )

    def test_429_honors_retry_after_and_preserves_windows(self):
        prior_success = self._cached_account()["last_usage"]["fetched_at"]
        error = self._http_error(
            429,
            {"type": "error", "error": {"message": "Slow down"}},
            retry_after=120,
        )
        result = self._fetch_with_usage(self._cached_account(), error)

        self.assertEqual(result["last_usage"]["error"], "Slow down")
        self.assertEqual(result["last_usage"]["error_kind"], "rate_limit")
        self.assertEqual(result["last_usage"]["last_success_at"], prior_success)
        self.assertNotEqual(result["last_usage"]["fetched_at"], prior_success)
        self.assertEqual(result["last_usage"]["five_hour"], USAGE_RESPONSE["five_hour"])
        self.assertEqual(result["last_usage"]["seven_day"], USAGE_RESPONSE["seven_day"])
        self.assert_retry_delay(result["last_usage"], 120)

    def test_chained_failures_preserve_original_success_time(self):
        acct = self._cached_account()
        prior_success = acct["last_usage"]["fetched_at"]
        first_error = self._http_error(429, {"error": {"message": "First"}})
        second_error = self._http_error(429, {"error": {"message": "Second"}})

        accounts._record_usage_http_error(
            acct, first_error, datetime(2026, 7, 12, 13, tzinfo=timezone.utc)
        )
        accounts._record_usage_http_error(
            acct, second_error, datetime(2026, 7, 12, 14, tzinfo=timezone.utc)
        )

        self.assertEqual(acct["last_usage"]["last_success_at"], prior_success)
        self.assertEqual(acct["last_usage"]["fetched_at"], "2026-07-12T14:00:00Z")

    def test_429_without_retry_after_uses_fallback(self):
        error = self._http_error(429, {"error": {"message": "Rate limited"}})
        result = self._fetch_with_usage(_acct(), error)

        self.assertEqual(result["last_usage"]["error_kind"], "rate_limit")
        self.assert_retry_delay(result["last_usage"], accounts.RATE_LIMIT_BACKOFF)

    def test_future_cooldown_skips_all_account_http_and_preserves_usage(self):
        acct = self._cached_account()
        acct["last_usage"].update(
            {
                "error": "Slow down",
                "error_kind": "rate_limit",
                "retry_until": (
                    datetime.now(timezone.utc) + timedelta(minutes=5)
                ).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
        before = json.dumps(acct["last_usage"], sort_keys=True)
        accounts.save_store({"accounts": [acct]}, path=self.path)

        with patch.object(accounts, "keychain_oauth") as keychain, patch.object(
            accounts, "fetch_profile_email"
        ) as profile, patch.object(accounts, "fetch_usage") as usage, patch.object(
            accounts, "_refresh"
        ) as refresh:
            result = accounts.fetch_all_usage(path=self.path)[0]

        keychain.assert_not_called()
        profile.assert_not_called()
        usage.assert_not_called()
        refresh.assert_not_called()
        self.assertEqual(json.dumps(result["last_usage"], sort_keys=True), before)

    def test_expired_cooldown_fetches_again(self):
        acct = self._cached_account()
        acct["last_usage"]["retry_until"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        accounts.save_store({"accounts": [acct]}, path=self.path)

        with patch.object(
            accounts, "keychain_oauth", side_effect=OSError("no keychain")
        ), patch.object(accounts, "fetch_usage", return_value=USAGE_RESPONSE) as usage:
            result = accounts.fetch_all_usage(path=self.path)[0]

        usage.assert_called_once()
        self.assertIsNone(result["last_usage"]["error"])

    def test_403_surfaces_api_message_and_does_not_refresh(self):
        message = "OAuth authentication is currently not allowed for this organization."
        error = self._http_error(
            403,
            {
                "type": "error",
                "error": {"type": "permission_error", "message": message},
            },
        )
        accounts.save_store({"accounts": [self._cached_account()]}, path=self.path)

        with patch.object(
            accounts, "keychain_oauth", side_effect=OSError("no keychain")
        ), patch.object(accounts, "fetch_usage", side_effect=error), patch.object(
            accounts, "_refresh"
        ) as refresh:
            result = accounts.fetch_all_usage(path=self.path)[0]

        refresh.assert_not_called()
        self.assertEqual(result["last_usage"]["error"], message)
        self.assertEqual(result["last_usage"]["error_kind"], "permission")
        self.assert_retry_delay(result["last_usage"], accounts.PERMISSION_BACKOFF)

    def test_401_still_force_refreshes_once_and_retries(self):
        unauthorized = self._http_error(401, {"error": {"message": "Unauthorized"}})
        refreshed = {
            "access_token": "new_at",
            "refresh_token": "new_rt",
            "expires_at": "2099-01-01T00:00:00Z",
        }
        accounts.save_store({"accounts": [_acct()]}, path=self.path)

        with patch.object(
            accounts, "keychain_oauth", side_effect=OSError("no keychain")
        ), patch.object(
            accounts, "fetch_usage", side_effect=[unauthorized, USAGE_RESPONSE]
        ) as usage, patch.object(
            accounts, "_refresh", return_value=refreshed
        ) as refresh:
            result = accounts.fetch_all_usage(path=self.path)[0]

        refresh.assert_called_once()
        self.assertEqual(usage.call_count, 2)
        self.assertIsNone(result["last_usage"]["error"])

    def test_keychain_403_does_not_fall_back_to_stored_credentials(self):
        error = self._http_error(403, {"error": {"message": "Org blocked"}})
        accounts.save_store({"accounts": [_acct()]}, path=self.path)

        with patch.object(
            accounts, "keychain_oauth", return_value={"access_token": "kc"}
        ), patch.object(
            accounts, "fetch_profile_email", return_value="a@b.com"
        ), patch.object(
            accounts, "fetch_usage", side_effect=error
        ) as usage:
            result = accounts.fetch_all_usage(path=self.path)[0]

        usage.assert_called_once()
        self.assertEqual(result["last_usage"]["error_kind"], "permission")

    def test_success_clears_prior_error_metadata(self):
        acct = self._cached_account()
        acct["last_usage"].update(
            {
                "error": "old",
                "error_kind": "rate_limit",
                "retry_until": "2020-01-01T00:00:00Z",
            }
        )
        result = self._fetch_with_usage(acct, USAGE_RESPONSE)

        self.assertIsNone(result["last_usage"]["error"])
        self.assertEqual(
            result["last_usage"]["last_success_at"],
            result["last_usage"]["fetched_at"],
        )
        self.assertNotIn("error_kind", result["last_usage"])
        self.assertNotIn("retry_until", result["last_usage"])

    def test_transient_error_clears_prior_cooldown_metadata(self):
        acct = self._cached_account()
        acct["last_usage"].update(
            {
                "error": "old rate limit",
                "error_kind": "rate_limit",
                "last_success_at": "2026-07-12T12:00:00Z",
                "retry_until": "2020-01-01T00:00:00Z",
            }
        )

        result = self._fetch_with_usage(acct, urllib.error.URLError("network down"))

        self.assertEqual(result["last_usage"]["five_hour"], USAGE_RESPONSE["five_hour"])
        self.assertEqual(result["last_usage"]["seven_day"], USAGE_RESPONSE["seven_day"])
        self.assertIn("network down", result["last_usage"]["error"])
        self.assertEqual(
            result["last_usage"]["last_success_at"], "2026-07-12T12:00:00Z"
        )
        self.assertIsNone(result["last_usage"]["error_kind"])
        self.assertIsNone(result["last_usage"]["retry_until"])

    def test_public_view_passes_error_kind_and_retry_until(self):
        acct = self._cached_account()
        acct["last_usage"].update(
            {
                "error": "Org blocked",
                "error_kind": "permission",
                "last_success_at": "2026-07-12T12:00:00Z",
                "retry_until": "2026-07-12T18:00:00Z",
            }
        )

        view = accounts.public_view([acct])[0]

        self.assertEqual(view["error_kind"], "permission")
        self.assertEqual(view["last_success_at"], "2026-07-12T12:00:00Z")
        self.assertEqual(view["retry_until"], "2026-07-12T18:00:00Z")


# ── five_hour: null (live API shape captured 2026-12-01) ─────────────────────

NULL_FIVE_HOUR_RESPONSE = {
    "five_hour": None,
    "seven_day": {"utilization": 82.0, "resets_at": "2026-12-02T10:59:59+00:00"},
    "limits": [
        {"kind": "weekly_all", "percent": 82, "resets_at": "2026-12-02T10:59:59+00:00"},
        {
            "kind": "weekly_scoped",
            "percent": 100,
            "resets_at": "2026-12-02T10:59:59+00:00",
            "scope": {"model": {"display_name": "Fable"}},
        },
    ],
}


def test_parse_usage_null_five_hour_is_no_window_not_crash():
    usage = accounts._parse_usage(NULL_FIVE_HOUR_RESPONSE)
    assert usage["five_hour"] == {
        "utilization": 0.0,
        "resets_at": None,
        "no_window": True,
    }
    assert usage["seven_day"]["utilization"] == 82.0
    assert usage["fable"]["utilization"] == 100


def test_parse_usage_null_seven_day_raises_value_error():
    with pytest.raises(ValueError):
        accounts._parse_usage({"five_hour": None, "seven_day": None})


def test_fetch_with_null_five_hour_records_fresh_usage(tmp_path):
    path = tmp_path / "s.json"
    accounts.save_store({"accounts": [_acct()]}, path=path)
    with patch.object(accounts, "_get_json", return_value=NULL_FIVE_HOUR_RESPONSE):
        result = accounts.fetch_all_usage(path=path)
    usage = result[0]["last_usage"]
    assert usage["error"] is None
    assert usage["five_hour"]["no_window"] is True
    assert usage["seven_day"]["utilization"] == 82.0


def test_parse_usage_missing_five_hour_key_raises_value_error():
    with pytest.raises(ValueError):
        accounts._parse_usage(
            {"seven_day": {"utilization": 20.0, "resets_at": "2026-12-02T10:59:59Z"}}
        )
