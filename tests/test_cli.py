"""Tests for cli.py - pricing, formatting, and cost calculation."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
import pytest
import cli
from account_profiles import load_registry
from cli import PRICING, get_pricing, calc_cost, fmt, fmt_cost


class TestGetPricing(unittest.TestCase):
    def test_exact_model_match(self):
        p = get_pricing("claude-opus-4-6")
        self.assertEqual(p["input"], 5.00)
        self.assertEqual(p["output"], 25.00)

    def test_all_known_models_have_pricing(self):
        for model in (
            "claude-opus-4-7",
            "claude-opus-4-6",
            "claude-opus-4-5",
            "claude-sonnet-4-7",
            "claude-sonnet-4-6",
            "claude-sonnet-4-5",
            "claude-haiku-4-7",
            "claude-haiku-4-6",
            "claude-haiku-4-5",
        ):
            p = get_pricing(model)
            self.assertGreater(p["input"], 0, f"Missing input price for {model}")
            self.assertGreater(p["output"], 0, f"Missing output price for {model}")

    def test_opus_5_has_explicit_entry(self):
        """Opus 5 must be priced explicitly, not via the opus substring fallback."""
        self.assertIn("claude-opus-5", PRICING)
        p = get_pricing("claude-opus-5")
        self.assertEqual(p["input"], 5.00)
        self.assertEqual(p["output"], 25.00)
        self.assertEqual(p["cache_read"], 0.50)
        self.assertEqual(p["cache_write"], 6.25)

    def test_opus_5_with_date_suffix(self):
        p = get_pricing("claude-opus-5-20260301")
        self.assertEqual(p["input"], 5.00)
        self.assertEqual(p["output"], 25.00)

    def test_opus_4_7_has_explicit_entry(self):
        """Regression guard for issue #61 — Opus 4.7 must be present."""
        p = get_pricing("claude-opus-4-7")
        self.assertEqual(p["input"], 5.00)
        self.assertEqual(p["output"], 25.00)

    def test_opus_4_7_with_date_suffix(self):
        """Model strings from JSONL often have date suffixes."""
        p = get_pricing("claude-opus-4-7-20260215")
        self.assertEqual(p["input"], 5.00)
        self.assertEqual(p["output"], 25.00)

    def test_prefix_match(self):
        # A model name with a suffix should still match the base
        p = get_pricing("claude-sonnet-4-6-20260401")
        self.assertEqual(p["input"], 3.00)
        self.assertEqual(p["output"], 15.00)

    def test_substring_match_opus(self):
        p = get_pricing("new-opus-5-model")
        self.assertEqual(p["input"], 5.00)
        self.assertEqual(p["output"], 25.00)

    def test_substring_match_sonnet(self):
        p = get_pricing("custom-sonnet-variant")
        self.assertEqual(p["input"], 3.00)
        self.assertEqual(p["output"], 15.00)

    def test_substring_match_haiku(self):
        p = get_pricing("experimental-haiku-fast")
        self.assertEqual(p["input"], 1.00)
        self.assertEqual(p["output"], 5.00)

    def test_substring_match_case_insensitive(self):
        p = get_pricing("Claude-Opus-Next")
        self.assertEqual(p["input"], 5.00)

    def test_prefix_takes_precedence_over_substring(self):
        # Exact prefix match should win over substring fallback
        p = get_pricing("claude-opus-4-6-preview")
        self.assertEqual(p["input"], 5.00)
        self.assertEqual(p["output"], 25.00)

    def test_unknown_model_returns_none(self):
        self.assertIsNone(get_pricing("glm-5.1"))
        self.assertIsNone(get_pricing("gpt-4o"))
        self.assertIsNone(get_pricing("some-unknown-model"))

    def test_none_model_returns_none(self):
        self.assertIsNone(get_pricing(None))

    def test_empty_string_returns_none(self):
        self.assertIsNone(get_pricing(""))

    def test_fable_5_exact(self):
        p = get_pricing("claude-fable-5")
        self.assertEqual(p["input"], 10.00)
        self.assertEqual(p["output"], 50.00)
        self.assertEqual(p["cache_read"], 1.00)
        self.assertEqual(p["cache_write"], 12.50)

    def test_fable_5_1_exact(self):
        p = get_pricing("claude-fable-5-1")
        self.assertEqual(p["input"], 10.00)
        self.assertEqual(p["output"], 50.00)
        self.assertEqual(p["cache_read"], 0.25)
        self.assertEqual(p["cache_write"], 12.50)

    def test_mythos_5_exact(self):
        p = get_pricing("claude-mythos-5")
        self.assertEqual(p["input"], 10.00)
        self.assertEqual(p["output"], 50.00)
        self.assertEqual(p["cache_read"], 1.00)
        self.assertEqual(p["cache_write"], 12.50)

    def test_opus_4_8_exact(self):
        p = get_pricing("claude-opus-4-8")
        self.assertEqual(p["input"], 5.00)
        self.assertEqual(p["output"], 25.00)
        self.assertEqual(p["cache_read"], 0.50)
        self.assertEqual(p["cache_write"], 6.25)

    def test_fable_keyword_fallback(self):
        p = get_pricing("some-fable-model-future")
        self.assertEqual(p["input"], 10.00)

    def test_mythos_keyword_fallback(self):
        p = get_pricing("experimental-mythos-v2")
        self.assertEqual(p["input"], 10.00)


class TestCalcCost(unittest.TestCase):
    def test_basic_cost_calculation(self):
        # 1M input tokens of Sonnet at $3/MTok = $3.00
        cost = calc_cost("claude-sonnet-4-6", 1_000_000, 0, 0, 0)
        self.assertAlmostEqual(cost, 3.00)

    def test_output_tokens(self):
        # 1M output tokens of Sonnet at $15/MTok = $15.00
        cost = calc_cost("claude-sonnet-4-6", 0, 1_000_000, 0, 0)
        self.assertAlmostEqual(cost, 15.00)

    def test_cache_read_discount(self):
        # Cache read = 10% of input price
        # 1M cache_read of Opus at $5 * 0.10 = $0.50
        cost = calc_cost("claude-opus-4-6", 0, 0, 1_000_000, 0)
        self.assertAlmostEqual(cost, 0.50)

    def test_cache_creation_premium(self):
        # Cache creation = 125% of input price
        # 1M cache_creation of Opus at $5 * 1.25 = $6.25
        cost = calc_cost("claude-opus-4-6", 0, 0, 0, 1_000_000)
        self.assertAlmostEqual(cost, 6.25)

    def test_combined_cost(self):
        cost = calc_cost(
            "claude-haiku-4-5",
            inp=500_000,
            out=100_000,
            cache_read=200_000,
            cache_creation=50_000,
        )
        expected = (
            500_000 * 1.00 / 1_000_000  # input
            + 100_000 * 5.00 / 1_000_000  # output
            + 200_000 * 1.00 * 0.10 / 1_000_000  # cache read
            + 50_000 * 1.00 * 1.25 / 1_000_000  # cache creation
        )
        self.assertAlmostEqual(cost, expected)

    def test_zero_tokens(self):
        cost = calc_cost("claude-opus-4-6", 0, 0, 0, 0)
        self.assertEqual(cost, 0.0)

    def test_unknown_model_costs_zero(self):
        cost = calc_cost("glm-5.1", 1_000_000, 500_000, 100_000, 50_000)
        self.assertEqual(cost, 0.0)

    def test_non_anthropic_model_costs_zero(self):
        cost = calc_cost("gpt-4o", 1_000_000, 500_000, 0, 0)
        self.assertEqual(cost, 0.0)


class TestFmt(unittest.TestCase):
    def test_millions(self):
        self.assertEqual(fmt(1_500_000), "1.50M")
        self.assertEqual(fmt(1_000_000), "1.00M")

    def test_thousands(self):
        self.assertEqual(fmt(1_500), "1.5K")
        self.assertEqual(fmt(1_000), "1.0K")

    def test_small_numbers(self):
        self.assertEqual(fmt(999), "999")
        self.assertEqual(fmt(0), "0")


class TestFmtCost(unittest.TestCase):
    def test_formatting(self):
        self.assertEqual(fmt_cost(3.0), "$3.0000")
        self.assertEqual(fmt_cost(0.0001), "$0.0001")
        self.assertEqual(fmt_cost(0), "$0.0000")


class TestPricingConsistency(unittest.TestCase):
    """Ensure CLI pricing matches known Anthropic API rates."""

    def test_opus_pricing(self):
        for model in ("claude-opus-4-7", "claude-opus-4-6", "claude-opus-4-5"):
            p = get_pricing(model)
            self.assertEqual(p["input"], 5.00, f"{model} input price wrong")
            self.assertEqual(p["output"], 25.00, f"{model} output price wrong")

    def test_sonnet_pricing(self):
        for model in ("claude-sonnet-4-7", "claude-sonnet-4-6", "claude-sonnet-4-5"):
            p = get_pricing(model)
            self.assertEqual(p["input"], 3.00, f"{model} input price wrong")
            self.assertEqual(p["output"], 15.00, f"{model} output price wrong")

    def test_haiku_pricing(self):
        for model in ("claude-haiku-4-7", "claude-haiku-4-6", "claude-haiku-4-5"):
            p = get_pricing(model)
            self.assertEqual(p["input"], 1.00, f"{model} input price wrong")
            self.assertEqual(p["output"], 5.00, f"{model} output price wrong")


class TestDashboardNoBrowser(unittest.TestCase):
    """The VS Code extension passes --no-browser; CLI users get a browser."""

    def test_no_browser_suppresses_webbrowser(self):
        with mock.patch.object(cli, "cmd_scan"), mock.patch(
            "dashboard.serve"
        ) as mock_serve, mock.patch("webbrowser.open") as mock_open, redirect_stdout(
            io.StringIO()
        ):
            cli.cmd_dashboard(host="127.0.0.1", port=9999, no_browser=True)
            mock_open.assert_not_called()
            mock_serve.assert_called_once()

    def test_test_mode_skips_scans_and_starts_isolated_server(self):
        with mock.patch.object(cli, "cmd_scan") as mock_scan, mock.patch(
            "dashboard.serve"
        ) as mock_serve, redirect_stdout(io.StringIO()):
            cli.cmd_dashboard(
                host="127.0.0.1", port=9999, no_browser=True, test_mode=True
            )
            mock_scan.assert_not_called()
            mock_serve.assert_called_once_with(
                host="127.0.0.1", port=9999, test_mode=True
            )


class TestLocalAccountSetup(unittest.TestCase):
    def test_profile_routing_uses_the_subcommand_not_a_later_argument(self):
        self.assertIsNone(cli._profile_arguments(["remove", "samples"]))
        self.assertEqual(
            cli._profile_arguments(
                ["--store", "/tmp/accounts.json", "setup", "--label", "Work Max"]
            ),
            ["--store", "/tmp/accounts.json", "setup", "--label", "Work Max"],
        )

    def test_setup_parser_accepts_guided_account_arguments(self):
        args = cli._account_parser().parse_args(
            ["setup", "--label", "Studio Max", "--providers", "codex"]
        )
        self.assertEqual(args.action, "setup")
        self.assertEqual(args.label, "Studio Max")
        self.assertEqual(args.providers, "codex")

    def test_profile_id_is_safe_and_deduplicated(self):
        registry = {"profiles": [{"id": "studio-max"}]}
        self.assertEqual(
            cli._profile_id_for_label("Studio Max!", registry), "studio-max-2"
        )

    def test_setup_saves_only_sanitized_connected_account_snapshots(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory) / "accounts.json"
            claude_snapshot = {
                "available": True,
                "source": "claude-cli",
                "account": {
                    "email": "studio@example.com",
                    "plan": "max",
                    "accessToken": "must-not-leak",
                },
                "windows": {},
            }
            codex_snapshot = {
                "available": True,
                "source": "codex-app-server",
                "account": {"email": "studio@example.com", "plan": "max"},
                "windows": {},
                "reset_credits": {"available_count": 2, "credit_id": "must-not-leak"},
            }
            with mock.patch(
                "connectors.claude_subscription.read_subscription",
                return_value=claude_snapshot,
            ), mock.patch(
                "connectors.codex_subscription.read_subscription",
                return_value=codex_snapshot,
            ), redirect_stdout(
                io.StringIO()
            ):
                cli.cmd_accounts(
                    ["--store", str(store), "setup", "--label", "Studio Max"]
                )

            registry = load_registry(store)
            profile = registry["profiles"][0]
            self.assertEqual(profile["label"], "Studio Max")
            self.assertEqual(set(profile["providers"]), {"claude", "codex"})
            serialized = store.read_text(encoding="utf-8")
            self.assertNotIn("accessToken", serialized)
            self.assertNotIn("must-not-leak", serialized)


if __name__ == "__main__":
    unittest.main()


# ── Task 4: accounts CLI helpers ──────────────────────────────────────────────


def test_parse_keychain_credentials():
    raw = json.dumps(
        {
            "claudeAiOauth": {
                "accessToken": "at",
                "refreshToken": "rt",
                "expiresAt": 1781000000000,
                "subscriptionType": "max",
            }
        }
    )
    oauth = cli.parse_keychain_credentials(raw)
    assert oauth["access_token"] == "at"
    assert oauth["refresh_token"] == "rt"
    assert oauth["expires_at"] == "2026-06-09T10:13:20Z"


def test_accounts_remove_without_email_prints_usage(capsys):
    cli.cmd_accounts(rest=["remove"])
    out = capsys.readouterr().out
    assert "usage: cli.py accounts remove <email>" in out


# ── accounts add --quiet: launchd re-capture path ───────────────────────────

# fmt: off
_FRESH = {"access_token": "new", "refresh_token": "newr",
          "expires_at": "2099-01-01T00:00:00Z"}
_USAGE = {"five_hour": {"utilization": 3.0, "resets_at": "2099"},
          "seven_day": {"utilization": 9.0, "resets_at": "2099"}}
# fmt: on


def test_quiet_existing_account_recaptures_not_upserts():
    """Existing account -> update_oauth (preserve history), never upsert."""
    with mock.patch.object(cli, "_read_keychain", return_value="{}"), mock.patch.object(
        cli, "parse_keychain_credentials", return_value=_FRESH
    ), mock.patch("accounts.fetch_profile_email", return_value="x@y.com"), mock.patch(
        "accounts.fetch_usage", return_value=_USAGE
    ), mock.patch(
        "accounts.load_store", return_value={"accounts": [{"email": "x@y.com"}]}
    ), mock.patch(
        "accounts.update_oauth"
    ) as upd, mock.patch(
        "accounts.upsert_account"
    ) as ups:
        cli.cmd_accounts(["add", "--quiet"])
    upd.assert_called_once_with("x@y.com", _FRESH, _USAGE)
    ups.assert_not_called()


def test_quiet_new_account_without_billing_exits():
    """A brand-new account in --quiet mode can't prompt -> hard exit."""
    with mock.patch.object(cli, "_read_keychain", return_value="{}"), mock.patch.object(
        cli, "parse_keychain_credentials", return_value=_FRESH
    ), mock.patch("accounts.fetch_profile_email", return_value="z@new.com"), mock.patch(
        "accounts.fetch_usage", return_value=_USAGE
    ), mock.patch(
        "accounts.load_store", return_value={"accounts": []}
    ), mock.patch(
        "accounts.upsert_account"
    ) as ups:
        with pytest.raises(SystemExit):
            cli.cmd_accounts(["add", "--quiet"])
    ups.assert_not_called()


def test_quiet_new_account_with_billing_day_upserts():
    """New account + --billing-day registers a full record non-interactively."""
    with mock.patch.object(cli, "_read_keychain", return_value="{}"), mock.patch.object(
        cli, "parse_keychain_credentials", return_value=_FRESH
    ), mock.patch("accounts.fetch_profile_email", return_value="z@new.com"), mock.patch(
        "accounts.fetch_usage", return_value=_USAGE
    ), mock.patch(
        "accounts.load_store", return_value={"accounts": []}
    ), mock.patch(
        "accounts.upsert_account"
    ) as ups:
        cli.cmd_accounts(["add", "--quiet", "--billing-day", "10"])
    ups.assert_called_once()
    rec = ups.call_args[0][0]
    assert rec["email"] == "z@new.com" and rec["billing_day"] == 10


# ── accounts refresh: server-independent token rotation ─────────────────────


def test_refresh_calls_fetch_all_and_reports(capsys):
    """'accounts refresh' rotates via fetch_all_usage (no HTTP server)."""
    accts = [
        {"email": "a@b.com", "last_usage": {"error": None}},
        {"email": "c@d.com", "last_usage": {"error": "HTTP Error 400: Bad Request"}},
    ]
    with mock.patch("accounts.fetch_all_usage", return_value=accts) as faus:
        cli.cmd_accounts(["refresh"])
    faus.assert_called_once_with()
    out = capsys.readouterr()
    assert "Refreshed 2 account(s); 1 healthy." in out.out
    assert "c@d.com" in out.err  # errored account surfaced to stderr


def test_freshness_tick_invokes_run_once():
    import freshness_watch

    with mock.patch.object(freshness_watch, "run_once") as ro:
        cli.cmd_freshness_tick()
    ro.assert_called_once_with()


def test_daemons_report_handles_zero_count_buckets(capsys):
    """A clean bucket can be absent from Counter-derived JSON without crashing."""
    report = {
        "counts": {"HEALTHY": 5, "WASTE": 2},
        "registry_path": "/tmp/daemons.json",
        "daemons": [],
        "rogues": [],
    }
    with mock.patch("classify.build_report", return_value=report):
        cli.cmd_daemons()

    out = capsys.readouterr().out
    assert "HEALTHY=5" in out
    assert "WASTE=2" in out
    assert "BROKEN=0" in out
    assert "DISABLED-DRIFT=0" in out
    assert "UNDECLARED=0" in out
    assert "ROGUE=0" in out


def test_account_window_shows_none_for_no_five_hour_window():
    import cli

    entry = {
        "state": "fresh",
        "windows": {"five_hour": {"remaining_pct": 100, "no_window": True}},
    }
    assert cli._account_window(entry, "five_hour") == "none"


def test_account_window_marks_cached_values_when_not_fresh():
    import cli

    entry = {
        "state": "token-stale",
        "windows": {"seven_day": {"remaining_pct": 35}},
    }
    assert cli._account_window(entry, "seven_day") == "35%⚠"
    assert cli._account_window(entry, "five_hour") == "--"


def test_account_window_plain_when_fresh():
    import cli

    entry = {"state": "fresh", "windows": {"seven_day": {"remaining_pct": 19}}}
    assert cli._account_window(entry, "seven_day") == "19%"


def test_account_window_trusts_fresh_flag_over_state_name():
    import cli

    entry = {"state": "ok", "fresh": True, "windows": {"seven_day": {"remaining_pct": 35}}}
    assert cli._account_window(entry, "seven_day") == "35%"


def test_account_window_marks_cached_no_window_when_not_fresh():
    import cli

    entry = {
        "state": "token-stale",
        "fresh": False,
        "windows": {"five_hour": {"remaining_pct": 100, "no_window": True}},
    }
    assert cli._account_window(entry, "five_hour") == "none⚠"
