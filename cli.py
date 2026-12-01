"""
cli.py - Command-line interface for the Claude Code usage dashboard.

Commands:
  scan      - Scan JSONL files and update the database
  today     - Print today's usage summary
  stats     - Print all-time usage statistics
  dashboard - Scan + open browser + start dashboard server
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import sqlite3
from pathlib import Path
from datetime import datetime, date, timedelta, timezone

DB_PATH = Path.home() / ".claude" / "usage.db"

PRICING = {
    "claude-fable-5-1": {
        "input": 10.00,
        "output": 50.00,
        "cache_read": 0.25,
        "cache_write": 12.50,
    },
    "claude-fable-5": {
        "input": 10.00,
        "output": 50.00,
        "cache_read": 1.00,
        "cache_write": 12.50,
    },
    "claude-mythos-5": {
        "input": 10.00,
        "output": 50.00,
        "cache_read": 1.00,
        "cache_write": 12.50,
    },
    "claude-opus-5": {
        "input": 5.00,
        "output": 25.00,
        "cache_read": 0.50,
        "cache_write": 6.25,
    },
    "claude-opus-4-8": {
        "input": 5.00,
        "output": 25.00,
        "cache_read": 0.50,
        "cache_write": 6.25,
    },
    "claude-opus-4-7": {
        "input": 5.00,
        "output": 25.00,
        "cache_read": 0.50,
        "cache_write": 6.25,
    },
    "claude-opus-4-6": {
        "input": 5.00,
        "output": 25.00,
        "cache_read": 0.50,
        "cache_write": 6.25,
    },
    "claude-opus-4-5": {
        "input": 5.00,
        "output": 25.00,
        "cache_read": 0.50,
        "cache_write": 6.25,
    },
    "claude-sonnet-5": {
        "input": 3.00,
        "output": 15.00,
        "cache_read": 0.30,
        "cache_write": 3.75,
    },
    "claude-sonnet-4-7": {
        "input": 3.00,
        "output": 15.00,
        "cache_read": 0.30,
        "cache_write": 3.75,
    },
    "claude-sonnet-4-6": {
        "input": 3.00,
        "output": 15.00,
        "cache_read": 0.30,
        "cache_write": 3.75,
    },
    "claude-sonnet-4-5": {
        "input": 3.00,
        "output": 15.00,
        "cache_read": 0.30,
        "cache_write": 3.75,
    },
    "claude-haiku-4-7": {
        "input": 1.00,
        "output": 5.00,
        "cache_read": 0.10,
        "cache_write": 1.25,
    },
    "claude-haiku-4-6": {
        "input": 1.00,
        "output": 5.00,
        "cache_read": 0.10,
        "cache_write": 1.25,
    },
    "claude-haiku-4-5": {
        "input": 1.00,
        "output": 5.00,
        "cache_read": 0.10,
        "cache_write": 1.25,
    },
}


def get_pricing(model):
    if not model:
        return None
    if model in PRICING:
        return PRICING[model]
    for key in PRICING:
        if model.startswith(key):
            return PRICING[key]
    # Substring fallback: match model family by keyword
    m = model.lower()
    if "fable" in m:
        return PRICING["claude-fable-5-1"]
    if "mythos" in m:
        return PRICING["claude-mythos-5"]
    if "opus" in m:
        return PRICING["claude-opus-5"]
    if "sonnet" in m:
        return PRICING["claude-sonnet-5"]
    if "haiku" in m:
        return PRICING["claude-haiku-4-5"]
    return None


def calc_cost(model, inp, out, cache_read, cache_creation):
    p = get_pricing(model)
    if not p:
        return 0.0
    return (
        inp * p["input"] / 1_000_000
        + out * p["output"] / 1_000_000
        + cache_read * p["cache_read"] / 1_000_000
        + cache_creation * p["cache_write"] / 1_000_000
    )


def fmt(n):
    if n >= 1_000_000:
        return f"{n/1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}K"
    return str(n)


def fmt_cost(c):
    return f"${c:.4f}"


def hr(char="-", width=60):
    print(char * width)


def require_db():
    if not DB_PATH.exists():
        print("Database not found. Run: python cli.py scan")
        sys.exit(1)
    return sqlite3.connect(DB_PATH)


# ── Commands ──────────────────────────────────────────────────────────────────


def cmd_scan(projects_dir=None):
    from scanner import scan

    scan(projects_dir=Path(projects_dir) if projects_dir else None)


def cmd_today():
    conn = require_db()
    conn.row_factory = sqlite3.Row
    today = date.today().isoformat()

    rows = conn.execute(
        """
        SELECT
            COALESCE(model, 'unknown') as model,
            SUM(input_tokens)          as inp,
            SUM(output_tokens)         as out,
            SUM(cache_read_tokens)     as cr,
            SUM(cache_creation_tokens) as cc,
            COUNT(*)                   as turns
        FROM turns
        WHERE substr(timestamp, 1, 10) = ?
        GROUP BY model
        ORDER BY inp + out DESC
    """,
        (today,),
    ).fetchall()

    sessions = conn.execute(
        """
        SELECT COUNT(DISTINCT session_id) as cnt
        FROM turns
        WHERE substr(timestamp, 1, 10) = ?
    """,
        (today,),
    ).fetchone()

    print()
    hr()
    print(f"  Today's Usage  ({today})")
    hr()

    if not rows:
        print("  No usage recorded today.")
        print()
        return

    total_inp = total_out = total_cr = total_cc = total_turns = 0
    total_cost = 0.0

    for r in rows:
        cost = calc_cost(
            r["model"], r["inp"] or 0, r["out"] or 0, r["cr"] or 0, r["cc"] or 0
        )
        total_cost += cost
        total_inp += r["inp"] or 0
        total_out += r["out"] or 0
        total_cr += r["cr"] or 0
        total_cc += r["cc"] or 0
        total_turns += r["turns"]
        print(
            f"  {r['model']:<30}  turns={r['turns']:<4}  in={fmt(r['inp'] or 0):<8}  out={fmt(r['out'] or 0):<8}  cost={fmt_cost(cost)}"
        )

    hr()
    print(
        f"  {'TOTAL':<30}  turns={total_turns:<4}  in={fmt(total_inp):<8}  out={fmt(total_out):<8}  cost={fmt_cost(total_cost)}"
    )
    print()
    print(f"  Sessions today:   {sessions['cnt']}")
    print(f"  Cache read:       {fmt(total_cr)}")
    print(f"  Cache creation:   {fmt(total_cc)}")
    hr()
    print()
    conn.close()


def cmd_week():
    conn = require_db()
    conn.row_factory = sqlite3.Row

    today_d = date.today()
    start_d = today_d - timedelta(days=6)
    start = start_d.isoformat()
    end = today_d.isoformat()

    by_day_model = conn.execute(
        """
        SELECT
            substr(timestamp, 1, 10)   as day,
            COALESCE(model, 'unknown') as model,
            SUM(input_tokens)          as inp,
            SUM(output_tokens)         as out,
            SUM(cache_read_tokens)     as cr,
            SUM(cache_creation_tokens) as cc,
            COUNT(*)                   as turns
        FROM turns
        WHERE substr(timestamp, 1, 10) BETWEEN ? AND ?
        GROUP BY day, model
    """,
        (start, end),
    ).fetchall()

    by_model = conn.execute(
        """
        SELECT
            COALESCE(model, 'unknown') as model,
            SUM(input_tokens)          as inp,
            SUM(output_tokens)         as out,
            SUM(cache_read_tokens)     as cr,
            SUM(cache_creation_tokens) as cc,
            COUNT(*)                   as turns
        FROM turns
        WHERE substr(timestamp, 1, 10) BETWEEN ? AND ?
        GROUP BY model
        ORDER BY inp + out DESC
    """,
        (start, end),
    ).fetchall()

    sessions = conn.execute(
        """
        SELECT COUNT(DISTINCT session_id) as cnt
        FROM turns
        WHERE substr(timestamp, 1, 10) BETWEEN ? AND ?
    """,
        (start, end),
    ).fetchone()

    print()
    hr()
    print(f"  Weekly Usage  ({start} to {end})")
    hr()

    if not by_model:
        print("  No usage recorded in the last 7 days.")
        print()
        conn.close()
        return

    # Aggregate per-day across models (with per-turn cost attribution)
    per_day = {}
    for r in by_day_model:
        d = r["day"]
        bucket = per_day.setdefault(d, {"turns": 0, "inp": 0, "out": 0, "cost": 0.0})
        bucket["turns"] += r["turns"]
        bucket["inp"] += r["inp"] or 0
        bucket["out"] += r["out"] or 0
        bucket["cost"] += calc_cost(
            r["model"], r["inp"] or 0, r["out"] or 0, r["cr"] or 0, r["cc"] or 0
        )

    print("  By Day:")
    for i in range(7):
        d = (start_d + timedelta(days=i)).isoformat()
        b = per_day.get(d, {"turns": 0, "inp": 0, "out": 0, "cost": 0.0})
        print(
            f"    {d}  turns={b['turns']:<4}  in={fmt(b['inp']):<8}  out={fmt(b['out']):<8}  cost={fmt_cost(b['cost'])}"
        )

    hr()
    print("  By Model:")

    total_inp = total_out = total_cr = total_cc = total_turns = 0
    total_cost = 0.0
    for r in by_model:
        cost = calc_cost(
            r["model"], r["inp"] or 0, r["out"] or 0, r["cr"] or 0, r["cc"] or 0
        )
        total_cost += cost
        total_inp += r["inp"] or 0
        total_out += r["out"] or 0
        total_cr += r["cr"] or 0
        total_cc += r["cc"] or 0
        total_turns += r["turns"]
        print(
            f"    {r['model']:<30}  turns={r['turns']:<4}  in={fmt(r['inp'] or 0):<8}  out={fmt(r['out'] or 0):<8}  cost={fmt_cost(cost)}"
        )

    hr()
    print(
        f"    {'TOTAL':<30}  turns={total_turns:<4}  in={fmt(total_inp):<8}  out={fmt(total_out):<8}  cost={fmt_cost(total_cost)}"
    )
    print()
    print(f"  Sessions this week:  {sessions['cnt']}")
    print(f"  Cache read:          {fmt(total_cr)}")
    print(f"  Cache creation:      {fmt(total_cc)}")
    hr()
    print()
    conn.close()


def cmd_stats():
    conn = require_db()
    conn.row_factory = sqlite3.Row

    # Session-level info (count, date range)
    session_info = conn.execute("""
        SELECT
            COUNT(*)                  as sessions,
            MIN(first_timestamp)      as first,
            MAX(last_timestamp)       as last
        FROM sessions
    """).fetchone()

    # All-time totals from turns (more accurate — per-turn model attribution)
    totals = conn.execute("""
        SELECT
            SUM(input_tokens)             as inp,
            SUM(output_tokens)            as out,
            SUM(cache_read_tokens)        as cr,
            SUM(cache_creation_tokens)    as cc,
            COUNT(*)                      as turns
        FROM turns
    """).fetchone()

    # By model from turns (each turn has the actual model used)
    by_model = conn.execute("""
        SELECT
            COALESCE(model, 'unknown') as model,
            SUM(input_tokens)          as inp,
            SUM(output_tokens)         as out,
            SUM(cache_read_tokens)     as cr,
            SUM(cache_creation_tokens) as cc,
            COUNT(*)                   as turns,
            COUNT(DISTINCT session_id) as sessions
        FROM turns
        GROUP BY model
        ORDER BY inp + out DESC
    """).fetchall()

    # Top 5 projects from turns (join with sessions for project name)
    top_projects = conn.execute("""
        SELECT
            COALESCE(s.project_name, 'unknown') as project_name,
            SUM(t.input_tokens)  as inp,
            SUM(t.output_tokens) as out,
            COUNT(*)             as turns,
            COUNT(DISTINCT t.session_id) as sessions
        FROM turns t
        LEFT JOIN sessions s ON t.session_id = s.session_id
        GROUP BY s.project_name
        ORDER BY inp + out DESC
        LIMIT 5
    """).fetchall()

    # Daily average (last 30 days)
    daily_avg = conn.execute("""
        SELECT
            AVG(daily_inp) as avg_inp,
            AVG(daily_out) as avg_out
        FROM (
            SELECT
                substr(timestamp, 1, 10) as day,
                SUM(input_tokens) as daily_inp,
                SUM(output_tokens) as daily_out
            FROM turns
            WHERE timestamp >= datetime('now', '-30 days')
            GROUP BY day
        )
    """).fetchone()

    # Build total cost across all models
    total_cost = sum(
        calc_cost(r["model"], r["inp"] or 0, r["out"] or 0, r["cr"] or 0, r["cc"] or 0)
        for r in by_model
    )

    print()
    hr("=")
    print("  HotFix Ops Usage - All-Time Statistics")
    hr("=")

    first_date = (session_info["first"] or "")[:10]
    last_date = (session_info["last"] or "")[:10]
    print(f"  Period:           {first_date} to {last_date}")
    print(f"  Total sessions:   {session_info['sessions'] or 0:,}")
    print(f"  Total turns:      {fmt(totals['turns'] or 0)}")
    print()
    print(f"  Fresh input:      {fmt(totals['inp'] or 0):<12}  (cache excluded)")
    print(f"  Output tokens:    {fmt(totals['out'] or 0):<12}  (generated tokens)")
    print(f"  Cache read:       {fmt(totals['cr'] or 0):<12}  (90% cheaper than input)")
    print(f"  Cache creation:   {fmt(totals['cc'] or 0):<12}  (25% premium on input)")
    print()
    print(f"  Est. total cost:  ${total_cost:.4f}")
    hr()

    print("  By Model:")
    for r in by_model:
        cost = calc_cost(
            r["model"], r["inp"] or 0, r["out"] or 0, r["cr"] or 0, r["cc"] or 0
        )
        print(
            f"    {r['model']:<30}  sessions={r['sessions']:<4}  turns={fmt(r['turns'] or 0):<6}  "
            f"in={fmt(r['inp'] or 0):<8}  out={fmt(r['out'] or 0):<8}  cost={fmt_cost(cost)}"
        )

    hr()
    print("  Top Projects:")
    for r in top_projects:
        print(
            f"    {(r['project_name'] or 'unknown'):<40}  sessions={r['sessions']:<3}  "
            f"turns={fmt(r['turns'] or 0):<6}  tokens={fmt((r['inp'] or 0)+(r['out'] or 0))}"
        )

    if daily_avg["avg_inp"]:
        hr()
        print("  Daily Average (last 30 days):")
        print(f"    Input:   {fmt(int(daily_avg['avg_inp'] or 0))}")
        print(f"    Output:  {fmt(int(daily_avg['avg_out'] or 0))}")

    hr("=")
    print()
    conn.close()


def cmd_report(period: str = "today", view: str = "card") -> None:
    from views import table_report, card_report, spark_report

    conn = require_db()
    conn.row_factory = sqlite3.Row
    dispatch = {"table": table_report, "card": card_report, "spark": spark_report}
    fn = dispatch.get(view)
    if fn is None:
        print(f"Unknown view '{view}'. Choose: table, card, spark")
        conn.close()
        return
    fn(conn, period)
    conn.close()


def cmd_daemons(prompt=False, labels=None, out=None):
    import classify

    report = classify.build_report()
    c = report["counts"]

    if prompt:
        import promptgen

        report_daemons = report["daemons"]
        if labels:
            wanted = set(labels)
            selected = [d for d in report_daemons if d["label"] in wanted]
        else:
            selected = [
                d
                for d in report_daemons
                if d["bucket"] in (*classify.ALERT_BUCKETS, "UNDECLARED")
            ]
            selected += report["rogues"]
        text = promptgen.build_prompt(selected)
        if out:
            Path(out).write_text(text)
            print(f"Wrote repair prompt ({len(selected)} items) to {out}")
        else:
            print(text)
        return

    print()
    hr("=")
    print("  Daemon Health + Waste")
    hr("=")
    print(
        f"  HEALTHY={c.get('HEALTHY', 0)}  BROKEN={c.get('BROKEN', 0)}  "
        f"DISABLED-DRIFT={c.get('DISABLED-DRIFT', 0)}  WASTE={c.get('WASTE', 0)}"
    )
    print(
        f"  UNDECLARED={c.get('UNDECLARED', 0)}  "
        f"VENDOR-IGNORE={c.get('VENDOR-IGNORE', 0)}  ROGUE={c.get('ROGUE', 0)}"
    )
    print(f"  Registry: {report['registry_path']}")
    hr()

    for bucket in (*classify.ALERT_BUCKETS, "UNDECLARED"):
        flagged = [d for d in report["daemons"] if d["bucket"] == bucket]
        if not flagged:
            continue
        print(f"  {bucket}:")
        for d in flagged:
            print(f"    {d['label']}")
            print(f"      why: {'; '.join(d['reasons'])}")
            if d["remediation"]:
                print(f"      fix: {d['remediation']}")
    if report["rogues"]:
        print("  ROGUE processes:")
        for r in report["rogues"]:
            print(f"    pid {r['pid']}: {'; '.join(r['reasons'])}")
            print(f"      fix: {r['remediation']}")
    undeclared = sum(1 for d in report["daemons"] if d["bucket"] == "UNDECLARED")
    if undeclared:
        print(
            f"  {undeclared} UNDECLARED daemons need annotation in the registry "
            f"(run seed_manifest.py, then edit daemons.json)."
        )
    hr("=")
    print()


def cmd_dashboard(
    projects_dir=None, host=None, port=None, no_browser=False, test_mode=False
):
    if test_mode:
        print(
            "Starting isolated first-run preview "
            "(real histories and account data are not read)..."
        )
    else:
        print("Scanning Claude history...")
        cmd_scan(projects_dir=projects_dir)
        print("\nScanning Codex history...")
        import codex_scanner

        codex_scanner.scan(verbose=False)

    print("\nStarting dashboard server...")
    from dashboard import serve

    host = host or os.environ.get("HOST", "localhost")
    port = int(port or os.environ.get("PORT", "8080"))

    # Open a browser for users running this as a script (see README). The VS Code
    # extension passes --no-browser since it embeds the dashboard in a webview.
    if not no_browser:
        import webbrowser
        import threading
        import time

        def open_browser():
            time.sleep(1.0)
            webbrowser.open(f"http://{host}:{port}")

        threading.Thread(target=open_browser, daemon=True).start()

    serve(host=host, port=port, test_mode=test_mode)


# ── Account credential helpers ────────────────────────────────────────────────

KEYCHAIN_SERVICE = "Claude Code-credentials"
_KEYCHAIN_CMD = [
    "security",
    "find-generic-password",
]  # list-args; safe from shell injection


def parse_keychain_credentials(raw: str) -> dict[str, str]:
    """Parse macOS Keychain JSON into a normalised OAuth dict.

    Args:
        raw: JSON string from the security CLI.

    Returns:
        Dict with access_token, refresh_token, expires_at (ISO-8601 UTC).
    """
    creds = json.loads(raw)["claudeAiOauth"]
    exp = datetime.fromtimestamp(creds["expiresAt"] / 1000, tz=timezone.utc)
    return {
        "access_token": creds["accessToken"],
        "refresh_token": creds["refreshToken"],
        "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _read_keychain() -> str:
    """Read credentials from macOS Keychain; returns raw JSON string."""
    args = _KEYCHAIN_CMD + ["-s", KEYCHAIN_SERVICE, "-w"]
    result = subprocess.run(
        args, capture_output=True, text=True, check=True, timeout=10
    )
    return result.stdout.strip()


def cmd_freshness_tick() -> None:
    """Run one daemon-freshness watch cycle + heartbeat (re-homed off :8080)."""
    import freshness_watch  # local import — only needed for this subcommand

    freshness_watch.run_once()


def cmd_oauth_accounts(rest: list[str] | None = None) -> int | None:
    """Manage tracked Claude accounts for limit orbs."""
    import accounts as _accts  # local import — only needed for this subcommand

    rest = rest or []
    sub = rest[0] if rest else "list"

    if sub == "add":
        # --quiet: non-interactive (no prompts) for the launchd token-refresh
        # job. --billing-day N: supply the renewal day for a brand-new account
        # without prompting.
        quiet = "--quiet" in rest
        billing_arg = parse_named_arg(rest, "--billing-day")
        raw = _read_keychain()
        oauth = parse_keychain_credentials(raw)
        email = _accts.fetch_profile_email(oauth)
        try:
            usage = _accts.fetch_usage(oauth)
        except Exception as e:  # noqa: BLE001 — fresh token still worth saving
            usage = None
            if not quiet:
                print(f"Warning: usage fetch failed ({e}); saving credentials anyway.")
        if not email:
            if quiet:
                print(
                    "ERROR: could not detect account email from keychain",
                    file=sys.stderr,
                )
                sys.exit(1)
            email = input("Account email for these credentials: ").strip()
        elif not quiet:
            print(f"Detected account: {email}")

        # Re-capture path: account already tracked -> refresh credentials only,
        # preserving billing history (charges, intervals, billing_day, is_main).
        store = _accts.load_store()
        if any(a["email"] == email for a in store["accounts"]):
            _accts.update_oauth(email, oauth, usage)
            if not quiet:
                print(f"Refreshed credentials for {email}.")
            return

        # New account: needs a billing day.
        if billing_arg is not None:
            billing = billing_arg
        elif quiet:
            print(
                f"ERROR: {email} is new; --billing-day required in --quiet mode",
                file=sys.stderr,
            )
            sys.exit(1)
        else:
            billing = input("Billing renewal day-of-month (e.g. 11): ").strip()
        try:
            billing_day = int(billing)
        except ValueError:
            print(f"Invalid billing day: {billing!r} (expected a number 1-28)")
            return
        if not 1 <= billing_day <= 28:
            print(f"Billing day must be between 1 and 28, got {billing_day}")
            return
        if usage is None:
            try:
                usage = _accts.fetch_usage(oauth)
            except Exception as e:  # noqa: BLE001
                print(f"Cannot register new account without usage data: {e}")
                return
        _accts.upsert_account(
            {
                "email": email,
                "plan": "max_20x",
                "billing_day": billing_day,
                "oauth": oauth,
                "last_usage": {
                    **usage,
                    "fetched_at": datetime.now(timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                    "error": None,
                },
            }
        )
        print(f"Saved {email}. 5hr utilization: {usage['five_hour']['utilization']}%")

    elif sub == "list":
        for a in _accts.load_store()["accounts"]:
            u = a.get("last_usage") or {}
            err = f"  ERROR: {u['error']}" if u.get("error") else ""
            print(
                f"{a['email']:40s} billing day {a.get('billing_day')}  "
                f"last fetch {u.get('fetched_at', 'never')}{err}"
            )

    elif sub == "remove":
        if len(rest) < 2:
            print("usage: cli.py accounts remove <email>")
            return
        email = rest[1]
        store = _accts.load_store()
        store["accounts"] = [a for a in store["accounts"] if a["email"] != email]
        _accts.save_store(store)
        print(f"Removed {email}")

    elif sub == "refresh":
        # Server-independent token rotation: fetch_all_usage() refreshes +
        # persists each account's single-use OAuth chain (the keychain-owner
        # account uses live keychain creds, so it is never double-rotated).
        # This is what the :8080 POST /api/accounts/refresh did, minus the web
        # layer — lets the launchd job rotate orbs with no dashboard running.
        accts = _accts.fetch_all_usage()
        healthy = sum(1 for a in accts if not (a.get("last_usage") or {}).get("error"))
        print(f"Refreshed {len(accts)} account(s); {healthy} healthy.")
        degraded = False
        for a in accts:
            usage = a.get("last_usage") or {}
            err = usage.get("error")
            if err:
                degraded = True
                state = (
                    "AUTH-BROKEN: login again"
                    if usage.get("needs_relogin") or usage.get("error_kind") == "auth"
                    else (
                        "THROTTLED"
                        if usage.get("error_kind") == "rate_limit"
                        else "FAILED"
                    )
                )
                print(f"  {state} {a['email']}: {err}", file=sys.stderr)
        if degraded:
            print(
                "REFRESH DEGRADED: cached windows are diagnostic only, not fresh usage.",
                file=sys.stderr,
            )
            return 1
        return 0

    else:
        print("usage: cli.py accounts [add|list|remove <email>|refresh]")


def _account_window(entry: dict, key: str) -> str:
    """Format an account window without pretending missing or cached data is live.

    A window the API reports as not running shows ``none``; any value on a
    profile that is not ``fresh`` is a cached copy and carries a ``⚠``.
    """
    window = (entry.get("windows") or {}).get(key)
    if not window:
        return "--"
    if window.get("no_window"):
        return "none"
    cell = f"{window['remaining_pct']}%"
    is_fresh = entry.get("fresh", entry.get("state") == "fresh")
    return cell if is_fresh else f"{cell}⚠"


def _renews_cell(entry: dict) -> str:
    """Render one profile's next renewal as 'Mon DD (Nd)', or a loud gap marker."""
    billing = entry.get("billing") or {}
    if not billing.get("known"):
        return "unset"
    import datetime as _dt

    date = _dt.date.fromisoformat(billing["next_renewal"])
    return f"{date.strftime('%b %d')} ({billing['days_until']}d)"


def _print_subscriptions(snapshot: dict) -> None:
    """Print the distinct subscriptions billed, soonest renewal first."""
    subs = snapshot.get("subscriptions") or {}
    billed = subs.get("billed") or []
    unset = subs.get("unset_profiles") or []
    if not billed and not unset:
        return
    hr()
    print("  SUBSCRIPTIONS — distinct bills (shared profiles counted once)")
    for item in billed:
        cost = f"${item['cost_usd']:,.2f}" if item["cost_usd"] is not None else "cost?"
        if len(item["profiles"]) > 1:
            tag = f"  [{', '.join(item['profiles'])}]"
        elif not item["profiles"]:
            tag = "  [no local profile]"
        else:
            tag = ""
        print(
            f"    {item['subscription_id']:<24}{cost:>10} / {item['cycle']:<10}"
            f"renews {item['next_renewal']} ({item['days_until']}d){tag}"
        )
    unpriced = subs.get("unpriced_subscriptions") or []
    if billed:
        note = f"  (excludes {len(unpriced)} unpriced)" if unpriced else ""
        print(f"    {'MONTHLY TOTAL':<24}{subs['monthly_total_usd']:>10,.2f}{note}")
    if unpriced:
        print(
            f"    ! no cost on record: {', '.join(unpriced)}"
            "  — add cost_usd in accounts_registry.json"
        )
    if unset:
        print(f"    ! no billing date on record: {', '.join(unset)}")
        print("      add a 'billing' block in ~/.claude/accounts_registry.json")


def cmd_accounts_status(dry_run: bool = False, show_all: bool = False) -> int:
    """Print the fresh merged Claude/Codex account table."""
    import aggregator

    snapshot = aggregator.aggregate_accounts(dry_run=dry_run)
    shown = [entry for entry in snapshot["accounts"] if show_all or entry["active"]]
    hidden = [entry for entry in snapshot["accounts"] if not entry["active"]]
    print()
    hr("=")
    print("  ACCOUNTS — fresh merged Claude Max + Codex profile state")
    print(
        "  DRY RUN: no Claude keychain/API access"
        if dry_run
        else "  LIVE READ: no merged-result cache"
    )
    hr("=")
    print(
        f"  {'PROFILE':<30}{'PROVIDER':<9}{'STATE':<19}{'FABLE':<8}{'WEEK':<8}{'5H':<8}{'PLAN':<10}{'RENEWS':<16}"
    )
    for entry in shown:
        label = entry.get("email") or entry["id"]
        state = entry["state"] if entry["active"] else f"{entry['state']} (off)"
        fable = _account_window(entry, "fable")
        print(
            f"  {label:<30}{entry['provider']:<9}{state:<19}{fable:<8}{_account_window(entry, 'seven_day'):<8}{_account_window(entry, 'five_hour'):<8}{entry['plan']:<10}{_renews_cell(entry):<16}"
        )
        if entry.get("error"):
            print(f"    ! {entry['error']}")
    _print_subscriptions(snapshot)
    hr()
    print(
        f"  Fresh: {snapshot['summary']['fresh']}  Degraded: {snapshot['summary']['degraded']}"
    )
    if hidden and not show_all:
        names = ", ".join(item.get("email") or item["id"] for item in hidden)
        print(f"  Disabled, not counted or recommended: {names}  (--all to show)")
    print(
        "  AUTH-BROKEN entries require /login; NO-CREDENTIALS means no usable source."
    )
    hr("=")
    print()
    return 0 if snapshot["summary"]["degraded"] == 0 or dry_run else 1


def cmd_accounts_for(model: str, dry_run: bool = False) -> int:
    """Recommend the account/profile that can run ``model`` now."""
    import aggregator

    snapshot = aggregator.aggregate_accounts(dry_run=dry_run)
    decision = aggregator.choose_account(snapshot, model)
    print()
    hr("=")
    print(f"  ACCOUNTS FOR {model}")
    hr("=")
    selected = decision.get("recommendation")
    if selected is None:
        print(f"  NO FRESH PROFILE: {decision.get('reason', 'unavailable')}")
        hr("=")
        print()
        return 1
    print(f"  USE: {selected.get('email') or selected['id']}")
    print(f"  PROFILE: {selected['id']}")
    for reason in decision.get("reasons", []):
        print(f"  - {reason}")
    hr("=")
    print()
    return 0


def _profile_arguments(rest: list[str]) -> list[str] | None:
    """Return profile arguments when the credential-free profile surface is selected."""
    public_actions = {"setup", "snapshot", "reset", "samples"}
    if "profiles" in rest:
        index = rest.index("profiles")
        return rest[:index] + rest[index + 1 :]
    action = None
    index = 0
    while index < len(rest):
        value = rest[index]
        if value == "--store":
            index += 2
            continue
        if value == "--testing" or value.startswith("--store="):
            index += 1
            continue
        if not value.startswith("-"):
            action = value
            break
        index += 1
    return rest if action in public_actions else None


def cmd_accounts(rest: list[str] | None = None) -> int | None:
    """Route OAuth account-orb operations and credential-free profile operations."""
    arguments = rest or []
    profile_arguments = _profile_arguments(arguments)
    if profile_arguments is not None:
        from profile_cli import cmd_accounts as cmd_profile_accounts

        cmd_profile_accounts(profile_arguments)
        return None
    return cmd_oauth_accounts(arguments)


def _account_parser():
    """Expose the credential-free parser for integrations and tests."""
    from profile_cli import _account_parser as account_parser

    return account_parser()


def _profile_id_for_label(label: str, registry: dict) -> str:
    """Expose stable profile ID generation for integrations and tests."""
    from profile_cli import _profile_id_for_label as profile_id_for_label

    return profile_id_for_label(label, registry)


def cmd_profile_fable_next(arguments: list[str]) -> None:
    """Rank credential-free local Claude profiles."""
    from profile_cli import cmd_fable_next

    cmd_fable_next(arguments)


def cmd_codex_next(arguments: list[str]) -> None:
    """Rank credential-free Codex profiles without redeeming reset credits."""
    from profile_cli import cmd_codex_next as rank_codex_next

    rank_codex_next(arguments)


# ── Fable 5.1 account routing ─────────────────────────────────────────────────
# The usage API reports a real per-model weekly limit for Fable 5.1 (a
# `weekly_scoped` entry in raw["limits"] with scope.model.display_name ==
# "Fable" — see accounts._extract_fable_limit), so fable_room is read directly
# off the account, not estimated. Rank active accounts by that headroom,
# preferring a running weekly window (use-it-or-lose-it) over an idle reserve.
#
# Older/degraded API responses (or an account whose cache predates this field)
# may lack the "fable" window — fall back to the old worst-case estimate
# (weekly_remaining - 50%) in that case so routing degrades gracefully instead
# of crashing.

FABLE_CAP_PCT = 50  # fallback cap when the real per-model window is unavailable
DRAIN_BOOST = 100.0  # running-window bonus: burn a ticking clock before a reserve
FABLE_STATUS_MAX_AGE = timedelta(minutes=15)


def _fmt_reset_local(iso: str | None) -> str:
    """Render a UTC reset timestamp in local time as 'Jul 08 05:59', or '--'."""
    if not iso:
        return "--"
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    except (ValueError, AttributeError):
        return "--"
    return dt.strftime("%b %d %H:%M")


def _apply_registry_active(
    entries: list[dict], profiles: list | None = None
) -> list[dict]:
    """Override billing-derived ``active`` with the registry's flag, by email.

    usage_accounts.json subscription intervals lag real renewals and lapses;
    accounts_registry.json is the maintained source of which accounts are live.
    """
    if profiles is None:
        import account_registry as _registry  # local import — fable-next only

        try:
            profiles = _registry.load_registry()
        except (OSError, ValueError):
            return entries
    flags = {p.email: p.active for p in profiles if p.provider == "claude" and p.email}
    return [
        {**e, "active": flags[e["email"]]} if e.get("email") in flags else e
        for e in entries
    ]


def _fable_rank(entry: dict) -> dict:
    """Score one dashboard entry for Fable 5.1 suitability.

    Returns a dict with fable_room, score, and human reasons. score is None when
    the account is inactive or its usage is unavailable (excluded from routing).
    """
    if not entry.get("active"):
        return {
            "score": None,
            "fable_room": 0,
            "reasons": ["subscription inactive"],
            "unavailable_reason": "subscription_inactive",
        }
    w = entry.get("windows") or {}
    if "seven_day" not in w or "five_hour" not in w:
        return {
            "score": None,
            "fable_room": 0,
            "reasons": ["usage unavailable"],
            "unavailable_reason": "usage_missing",
        }

    weekly_free = w["seven_day"]["remaining_pct"]
    h5 = w["five_hour"]["remaining_pct"]
    if "fable" in w:
        fable_room = w["fable"]["remaining_pct"]
    else:
        fable_room = max(0, weekly_free - FABLE_CAP_PCT)
    if entry.get("error"):
        marker = (
            "auth-broken cached value"
            if entry.get("needs_relogin") or entry.get("error_kind") == "auth"
            else "stale cached value"
        )
        return {
            "score": None,
            "fable_room": fable_room,
            "reasons": [marker],
            "stale": True,
            "unavailable_reason": (
                "auth_broken"
                if entry.get("needs_relogin") or entry.get("error_kind") == "auth"
                else "stale_cache"
            ),
        }
    running = bool(w["seven_day"]["resets_at"])
    throttled = h5 < 15

    reasons = [f"{fable_room}% Fable room", f"{h5}% 5h free"]
    if fable_room <= 0:
        score = -1.0
        reasons.append("Fable budget spent this window")
    elif throttled:
        score = float(fable_room)  # usable, but 5h gate is nearly shut — no drain boost
        reasons.append("5h throttled — wait for 5h reset")
    else:
        score = fable_room + (DRAIN_BOOST if running else 0.0)
        reasons.append("running window — drain now" if running else "fresh reserve")
    if entry.get("is_main"):
        reasons.append("main")
    return {"score": score, "fable_room": fable_room, "reasons": reasons}


def _fable_runtime_status(
    entries: list[dict],
    *,
    owner: str | None,
    observed_at: datetime | None = None,
) -> dict:
    """Return a PII-free routing decision for the currently logged-in profile."""
    now = observed_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    current = next((entry for entry in entries if entry.get("email") == owner), None)
    base = {
        "schema_version": 1,
        "model": "claude-fable-5-1",
        "backup_model": "claude-opus-5",
        "available": False,
        "headroom_percent": 0,
        "observed_at": now.astimezone(timezone.utc).isoformat(),
    }
    if current is None:
        return {**base, "reason": "current_profile_unknown"}

    fetched_at = current.get("fetched_at")
    try:
        fetched = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00"))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return {**base, "reason": "usage_stale"}
    if (
        now.astimezone(timezone.utc) - fetched.astimezone(timezone.utc)
        > FABLE_STATUS_MAX_AGE
    ):
        return {**base, "reason": "usage_stale", "fetched_at": fetched.isoformat()}

    rank = _fable_rank(current)
    base["fetched_at"] = fetched.astimezone(timezone.utc).isoformat()
    if rank["score"] is None:
        return {**base, "reason": rank["unavailable_reason"]}
    windows = current.get("windows") or {}
    five_hour = (windows.get("five_hour") or {}).get("remaining_pct")
    if not isinstance(five_hour, (int, float)) or five_hour < 15:
        return {**base, "reason": "five_hour_throttled"}
    if rank["fable_room"] <= 0:
        return {**base, "reason": "fable_headroom_exhausted"}
    return {
        **base,
        "available": True,
        "headroom_percent": rank["fable_room"],
        "reason": "available",
    }


def _switch_to_live_keychain(_accts) -> str | None:
    """Record the live Claude Code credentials owner after an account switch.

    Run right after logging Claude Code into a different account: reads the live
    file-first credential chain, identifies the tracked account, and marks it as
    owner before fetching usage. OAuth material remains only in Claude Code's
    credential store.
    """
    try:
        oauth = _accts.keychain_oauth()
        email = _accts.fetch_profile_email(oauth)
    except Exception as e:  # noqa: BLE001 — no keychain / offline / bad token
        print(f"  Could not read Claude Code credentials: {e}")
        return None
    if not email:
        print("  Could not detect account email from Claude Code credentials.")
        return None
    tracked = {a["email"] for a in _accts.load_store()["accounts"]}
    if email not in tracked:
        print(f"  {email} is logged in but not tracked. Register it first:")
        print("    python3 ~/tools/claude-usage/cli.py accounts add")
        return None
    _accts.set_keychain_owner(email)
    _accts.fetch_all_usage()
    print(f"  Recorded live credentials owner -> {email}.")
    return email


def _norm_discount(raw: str | None) -> float:
    """Parse a discount arg into a 0..1 fraction. Accepts '30', '30%', or '0.3'."""
    if raw is None:
        return 0.30
    s = raw.strip().rstrip("%")
    try:
        v = float(s)
    except ValueError:
        return 0.30
    return v / 100 if v > 1 else v


def cmd_fable_cost(pattern: str | None = None, discount: str | None = None) -> None:
    """Price builds at Fable-5 extra-usage rates (full + discounted).

    Sums real token counts from usage.db for every project matching ``pattern``
    (SQL LIKE, case-insensitive substring) and prices them at Fable-5 API rates,
    regardless of the model actually used — the "what if this ran on Fable
    extra-usage" figure. With no pattern, prices every project.
    """
    conn = require_db()
    conn.row_factory = sqlite3.Row
    fab = PRICING["claude-fable-5-1"]
    frac = _norm_discount(discount)

    like = f"%{pattern}%" if pattern else "%"
    rows = conn.execute(
        """
        SELECT COALESCE(s.project_name, 'unknown') as proj,
               SUM(t.input_tokens)          as inp,
               SUM(t.output_tokens)         as out,
               SUM(t.cache_read_tokens)     as cr,
               SUM(t.cache_creation_tokens) as cc,
               COUNT(*)                     as turns,
               COUNT(DISTINCT t.session_id) as sess
        FROM turns t LEFT JOIN sessions s ON t.session_id = s.session_id
        WHERE COALESCE(s.project_name, 'unknown') LIKE ?
        GROUP BY proj
        ORDER BY (SUM(t.input_tokens) + SUM(t.cache_read_tokens)) DESC
    """,
        (like,),
    ).fetchall()
    conn.close()

    def fcost(r) -> float:
        return (
            (r["inp"] or 0) * fab["input"] / 1_000_000
            + (r["out"] or 0) * fab["output"] / 1_000_000
            + (r["cr"] or 0) * fab["cache_read"] / 1_000_000
            + (r["cc"] or 0) * fab["cache_write"] / 1_000_000
        )

    print()
    hr("=")
    print(
        f"  Fable-5 extra-usage cost  ·  match '{pattern or '*'}'  ·  {round(frac*100)}% off"
    )
    hr("=")
    if not rows:
        print(f"  No projects match '{pattern}'.")
        hr("=")
        print()
        return
    print(
        f"  {'PROJECT':<40}{'sess':>5}{'in':>8}{'out':>8}{'cacheR':>9}{'FULL':>11}{'DISC':>11}"
    )
    total = 0.0
    for r in rows:
        c = fcost(r)
        total += c
        print(
            f"  {r['proj'][:39]:<40}{r['sess']:>5}{fmt(r['inp'] or 0):>8}"
            f"{fmt(r['out'] or 0):>8}{fmt(r['cr'] or 0):>9}"
            f"{'$'+format(c, ',.2f'):>11}{'$'+format(c*(1-frac), ',.2f'):>11}"
        )
    hr()
    print(
        f"  {'TOTAL':<40}{'':>5}{'':>8}{'':>8}{'':>9}"
        f"{'$'+format(total, ',.2f'):>11}{'$'+format(total*(1-frac), ',.2f'):>11}"
    )
    hr("=")
    print()


def cmd_fable_next(
    refresh: bool = False,
    switch: bool = False,
    json_output: bool = False,
) -> None:
    """Recommend which account to use for Fable 5.1 work right now.

    Ranks active accounts by real per-model Fable headroom (from the API's
    weekly_scoped Fable limit; falls back to weekly_remaining - 50% estimate
    only if that field is missing), favoring a running weekly window over an
    idle reserve, and prints the exact login switch when the pick isn't the
    current keychain owner. With switch=True, first snapshots the live
    keychain (run after /login into the target account).
    """
    import accounts as _accts  # local import — only needed for this subcommand

    if switch:
        _switch_to_live_keychain(_accts)
    if refresh:
        _accts.fetch_all_usage(force=True)
    store = _accts.load_store()
    accts = store["accounts"]
    owner = store.get("keychain_owner")
    payload = _accts.dashboard_payload(accts)
    entries = _apply_registry_active(payload["accounts"])

    if json_output:
        print(json.dumps(_fable_runtime_status(entries, owner=owner), sort_keys=True))
        return

    ranked = []
    hidden = []
    for e in entries:
        if not e.get("active"):
            hidden.append(e["email"])
            continue
        r = _fable_rank(e)
        ranked.append((e, r))

    def sort_key(item):
        e, r = item
        s = r["score"] if r["score"] is not None else -999
        renews = e.get("renews_in_days")
        renews = renews if renews is not None else 999
        return (-s, renews, 0 if e.get("is_main") else 1)

    ranked.sort(key=sort_key)

    print()
    hr("=")
    print("  FABLE-NEXT — which account for Fable 5.1 work")
    hr("=")
    print(f"  Keychain now: {owner or 'unknown'}")
    print("  FABLE = real per-model weekly usage from the API")
    hr()
    print(
        f"  {'#':<3}{'ACCOUNT':<34}{'FABLE':<8}{'WEEK':<7}{'5H':<7}{'WKLY RESET':<14}"
    )
    pick = None
    for i, (e, r) in enumerate(ranked, 1):
        w = e.get("windows") or {}
        week = f"{w['seven_day']['remaining_pct']}%" if "seven_day" in w else "--"
        h5 = f"{w['five_hour']['remaining_pct']}%" if "five_hour" in w else "--"
        reset_src = w.get("fable") or w.get("seven_day") or {}
        reset = _fmt_reset_local(reset_src.get("resets_at")) if reset_src else "--"
        fable = (
            f"{r['fable_room']}%⚠"
            if r.get("stale")
            else f"{r['fable_room']}%" if r["score"] is not None else "n/a"
        )
        usable = r["score"] is not None and r["score"] > 0
        if pick is None and usable:
            pick = e
            marker = "→"
        else:
            marker = " "
        print(f"  {marker}{i:<2}{e['email']:<34}{fable:<8}{week:<7}{h5:<7}{reset:<14}")
    hr()
    if hidden:
        print(f"  Disabled, not ranked: {', '.join(hidden)}")
        hr()

    if pick is None:
        print("  No account has Fable room right now. All weekly windows >50% spent")
        print("  or 5h-throttled. Wait for the soonest weekly reset above.")
        hr("=")
        print()
        return

    _, pr = next(r for r in [(e, _fable_rank(e)) for e in [pick]])
    print(f"  USE: {pick['email']}")
    print(f"       {', '.join(pr['reasons'])}")
    if pick["email"] == owner:
        print("       already logged in — go.")
    else:
        print("       NOT the current login — switch:")
        print("         1. /login  (or `claude` → log in as this account)")
        print("         2. python3 ~/tools/claude-usage/cli.py fable-next --switch")
    hr("=")
    print()


# ── Entry point ───────────────────────────────────────────────────────────────

USAGE = """
HotFix Ops Usage Dashboard

Usage:
  python cli.py scan [--projects-dir PATH]   Scan JSONL files and update database
  python cli.py today                        Show today's usage summary
  python cli.py week                         Show last 7 days (per-day + by-model)
  python cli.py stats                        Show all-time statistics
  python cli.py dashboard [--projects-dir PATH] [--host HOST] [--port PORT] [--no-browser] [--test-mode]
                                                 Scan + start dashboard (opens a browser unless --no-browser)
  python cli.py daemons [--prompt] [--out FILE] [LABEL ...]
                                                 Daemon health/waste snapshot;
                                                 --prompt emits a repair prompt
  python cli.py report [today|week|month|all] [--view table|card|spark]
                                                 Usage report (default: today, card view)
  python cli.py accounts [add|list|remove|refresh]  Manage tracked Claude accounts for limit orbs
                                                 add [--quiet] [--billing-day N]
                                                 --quiet: no prompts (re-captures the live
                                                 keychain account, preserving billing history)
                                                 refresh: rotate every account's token now
                                                 (server-independent; no dashboard needed)
  python cli.py accounts-status [--dry-run] [--all]
                                                 Print fresh merged Claude/Codex account
                                                 state + subscription renewal dates;
                                                 --all also lists disabled accounts
  python cli.py accounts-for MODEL [--dry-run]   Recommend a fresh profile for MODEL
  python cli.py accounts setup --label LABEL  Save a credential-free local account profile
  python cli.py accounts profiles ...         Manage credential-free local account profiles
  python cli.py freshness-tick                One daemon-freshness watch cycle + heartbeat
                                                 (runs standalone, independent of the :8080 dashboard)
  python cli.py fable-next [--refresh] [--switch] [--json]
                                                 Recommend which account to use for Fable 5.1
                                                 work now (real per-model Fable usage from
                                                 the API, not an estimate);
                                                 --refresh fetches live usage first;
                                                 --switch snapshots the live keychain as the
                                                 new owner (run after logging into the target)
  python cli.py fable-next --profiles [--store PATH] [--testing]
                                                 Rank credential-free local Claude profiles
  python cli.py codex-next [--store PATH] [--testing]
                                                 Rank local Codex profiles; report reset
                                                 credits without redeeming them
  python cli.py fable-cost [PATTERN] [--discount N]
                                                 Price builds at Fable-5 extra-usage rates
                                                 (full + discounted). PATTERN = project
                                                 substring (default all); N = 30, 30%, or 0.3
"""

COMMANDS = {
    "scan": cmd_scan,
    "today": cmd_today,
    "week": cmd_week,
    "stats": cmd_stats,
    "dashboard": cmd_dashboard,
    "daemons": cmd_daemons,
    "report": cmd_report,
    "accounts": cmd_accounts,
    "accounts-status": cmd_accounts_status,
    "accounts-for": cmd_accounts_for,
    "freshness-tick": cmd_freshness_tick,
    "fable-next": cmd_fable_next,
    "fable-cost": cmd_fable_cost,
    "codex-next": cmd_codex_next,
}


def parse_named_arg(args, flag):
    """Extract a --flag VALUE pair from an argument list."""
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
    return None


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(USAGE)
        sys.exit(0)

    command = sys.argv[1]
    rest = sys.argv[2:]

    if "--help" in rest or "-h" in rest:
        print(USAGE)
        sys.exit(0)

    projects_dir = parse_named_arg(rest, "--projects-dir")

    if command == "dashboard":
        cmd_dashboard(
            projects_dir=projects_dir,
            host=parse_named_arg(rest, "--host"),
            port=parse_named_arg(rest, "--port"),
            no_browser="--no-browser" in rest,
            test_mode="--test-mode" in rest,
        )
    elif command == "scan" and projects_dir:
        cmd_scan(projects_dir=projects_dir)
    elif command == "daemons":
        out = parse_named_arg(rest, "--out")
        labels = []
        skip_next = False
        for i, a in enumerate(rest):
            if skip_next:
                skip_next = False
                continue
            if a == "--out":
                skip_next = True
            elif not a.startswith("--"):
                labels.append(a)
        cmd_daemons(prompt="--prompt" in rest, labels=labels or None, out=out)
    elif command == "report":
        period_arg = "today"
        view_arg = "card"
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--view" and i + 1 < len(rest):
                view_arg = rest[i + 1]
                i += 2
            elif not a.startswith("--"):
                period_arg = a
                i += 1
            else:
                i += 1
        cmd_report(period=period_arg, view=view_arg)
    elif command == "accounts":
        result = cmd_accounts(rest=rest)
        if result is not None:
            raise SystemExit(result)
    elif command == "accounts-status":
        raise SystemExit(
            cmd_accounts_status(dry_run="--dry-run" in rest, show_all="--all" in rest)
        )
    elif command == "accounts-for":
        model = next((item for item in rest if not item.startswith("--")), None)
        if model is None:
            print("usage: cli.py accounts-for MODEL [--dry-run]", file=sys.stderr)
            raise SystemExit(2)
        raise SystemExit(cmd_accounts_for(model, dry_run="--dry-run" in rest))
    elif command == "fable-next":
        if "--profiles" in rest:
            cmd_profile_fable_next([value for value in rest if value != "--profiles"])
        else:
            cmd_fable_next(
                refresh="--refresh" in rest,
                switch="--switch" in rest,
                json_output="--json" in rest,
            )
    elif command == "codex-next":
        cmd_codex_next(rest)
    elif command == "fable-cost":
        pattern = next((a for a in rest if not a.startswith("--")), None)
        cmd_fable_cost(pattern=pattern, discount=parse_named_arg(rest, "--discount"))
    else:
        COMMANDS[command]()
