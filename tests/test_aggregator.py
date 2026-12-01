"""Tests for fresh unified account aggregation and routing."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import aggregator
from account_registry import load_registry


def _registry(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "accounts": [
                    {
                        "id": "claude-test",
                        "email": "andrew@mightyphotobooths.com",
                        "provider": "claude",
                        "config_dir": str(path.parent / "claude"),
                        "keychain_slot": None,
                        "plan": "max_20x",
                        "caps": ["fable"],
                        "active": True,
                        "is_main": True,
                    }
                ]
            }
        )
    )


def test_dry_run_does_not_read_claude_usage_api(tmp_path: Path) -> None:
    registry_path = tmp_path / "accounts_registry.json"
    _registry(registry_path)
    with mock.patch.object(aggregator.accounts, "fetch_all_usage") as fetch:
        snapshot = aggregator.aggregate_accounts(
            registry_path, tmp_path / "cache.json", dry_run=True
        )

    fetch.assert_not_called()
    assert snapshot["accounts"][0]["state"] == "dry-run"


def test_registry_is_static_metadata_not_live_cache(tmp_path: Path) -> None:
    registry_path = tmp_path / "accounts_registry.json"
    _registry(registry_path)

    profile = load_registry(registry_path)[0]

    assert profile.email == "andrew@mightyphotobooths.com"
    assert profile.keychain_slot is None
    assert not hasattr(profile, "oauth")


def test_fable_routing_rejects_auth_broken_cached_window() -> None:
    snapshot = {
        "accounts": [
            {
                "id": "broken",
                "provider": "claude",
                "email": "andrew@mightyphotobooths.com",
                "active": True,
                "fresh": False,
                "is_main": True,
                "windows": {
                    "five_hour": {"remaining_pct": 80, "resets_at": None},
                    "seven_day": {"remaining_pct": 60, "resets_at": None},
                    "fable": {"remaining_pct": 20, "resets_at": None},
                },
            }
        ]
    }

    decision = aggregator.choose_account(snapshot, "fable")

    assert decision["recommendation"] is None
    assert "no fresh" in decision["reason"]


def test_no_credentials_state_is_distinct_from_stored_auth_failure(
    tmp_path: Path,
) -> None:
    """No usable source must not render as a stale stored refresh token."""
    registry_path = tmp_path / "accounts_registry.json"
    _registry(registry_path)
    with mock.patch.object(
        aggregator.accounts,
        "fetch_all_usage",
        return_value=[
            {
                "email": "andrew@mightyphotobooths.com",
                "last_usage": {
                    "error": "No usable Claude Code credentials (credentials-file: missing; keychain: scanned=1, empty_rejected=1).",
                    "error_kind": "no_credentials",
                    "needs_relogin": False,
                },
            }
        ],
    ), mock.patch.object(
        aggregator,
        "_keychain_health",
        return_value={"accessible": False, "error": "keychain unavailable"},
    ):
        snapshot = aggregator.aggregate_accounts(registry_path, tmp_path / "cache.json")

    assert snapshot["accounts"][0]["state"] == "no-credentials"
    assert snapshot["accounts"][0]["error_kind"] == "no_credentials"


def test_rotated_stored_copy_reads_token_stale_not_auth_broken(
    tmp_path: Path,
) -> None:
    """A dead snapshot of a live login must not claim the login needs /login."""
    registry_path = tmp_path / "accounts_registry.json"
    _registry(registry_path)
    with mock.patch.object(
        aggregator.accounts,
        "fetch_all_usage",
        return_value=[
            {
                "email": "andrew@mightyphotobooths.com",
                "last_usage": {
                    "error": "Saved token copy is stale (Claude Code rotated it).",
                    "error_kind": "stale_copy",
                    "needs_relogin": False,
                },
            }
        ],
    ), mock.patch.object(
        aggregator,
        "_keychain_health",
        return_value={"accessible": True, "error": None},
    ):
        snapshot = aggregator.aggregate_accounts(registry_path, tmp_path / "cache.json")

    assert snapshot["accounts"][0]["state"] == "token-stale"
    assert snapshot["accounts"][0]["fresh"] is False


def test_windows_keep_no_window_flag_for_null_five_hour():
    usage = {
        "five_hour": {"utilization": 0.0, "resets_at": None, "no_window": True},
        "seven_day": {"utilization": 82.0, "resets_at": "2026-12-02T10:59:59Z"},
    }
    windows = aggregator._windows(usage)
    assert windows["five_hour"] == {
        "remaining_pct": 100,
        "resets_at": None,
        "no_window": True,
    }
    assert "no_window" not in windows["seven_day"]
