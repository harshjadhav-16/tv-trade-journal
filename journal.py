#!/usr/bin/env python3
"""
TradingView Webhook -> SQLite Trade Journal & R-Multiple Analyzer

Software tooling only: this records closed trades you send it and computes
statistics. It does not generate signals, give advice, or place orders.

Usage:
    python journal.py demo            # seed synthetic trades + print report
    python journal.py report          # print report for an existing journal
    WEBHOOK_SECRET=... python journal.py serve   # start the webhook receiver
"""
import argparse
import hashlib
import hmac
import json
import math
import os
import random
import sqlite3
import statistics
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

DB_PATH = os.getenv("JOURNAL_DB", "journal.db")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id     TEXT    NOT NULL UNIQUE,          -- idempotency key
    received_at  TEXT    NOT NULL,
    strategy     TEXT    NOT NULL,
    symbol       TEXT    NOT NULL,
    side         TEXT    NOT NULL CHECK (side IN ('long', 'short')),
    entry_price  REAL    NOT NULL,
    stop_price   REAL    NOT NULL,
    exit_price   REAL    NOT NULL,
    qty          REAL    NOT NULL,
    pnl          REAL    NOT NULL,                 -- in quote currency
    r_multiple   REAL    NOT NULL                  -- pnl / initial risk
);
CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT NOT NULL,
    event_id  TEXT,
    status    TEXT NOT NULL,                       -- accepted | duplicate | rejected
    detail    TEXT
);
"""


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
def connect(path=None):
    conn = sqlite3.connect(path or DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")      # readers don't block the writer
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def audit(conn, event_id, status, detail=""):
    conn.execute(
        "INSERT INTO audit_log (ts, event_id, status, detail) VALUES (?, ?, ?, ?)",
        (now_iso(), event_id, status, detail),
    )
    conn.commit()


# --------------------------------------------------------------------------
# Core maths
# --------------------------------------------------------------------------
def compute_trade(side, entry, stop, exit_, qty):
    """Return (pnl, r_multiple). R = result / initial risk per unit."""
    if side == "long" and not stop < entry:
        raise ValueError("long trade: stop must be below entry")
    if side == "short" and not stop > entry:
        raise ValueError("short trade: stop must be above entry")
    risk_per_unit = abs(entry - stop)
    move = (exit_ - entry) if side == "long" else (entry - exit_)
    return move * qty, move / risk_per_unit


def make_event_id(payload):
    """Fallback idempotency key: a hash of the trade fields. Send your own
    event_id (e.g. TradingView's order id + bar time) for exact control."""
    canon = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()[:20]


def record_trade(conn, *, strategy, symbol, side, entry, stop, exit, qty,
                 event_id=None, received_at=None):
    """Insert one closed trade. Returns ('accepted' | 'duplicate', r_multiple)."""
    side = side.lower()
    pnl, r = compute_trade(side, entry, stop, exit, qty)
    event_id = event_id or make_event_id(
        dict(strategy=strategy, symbol=symbol, side=side, entry=entry,
             stop=stop, exit=exit, qty=qty)
    )
    try:
        conn.execute(
            """INSERT INTO trades (event_id, received_at, strategy, symbol, side,
                                   entry_price, stop_price, exit_price, qty, pnl, r_multiple)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (event_id, received_at or now_iso(), strategy, symbol, side,
             entry, stop, exit, qty, pnl, r),
        )
        conn.commit()
    except sqlite3.IntegrityError:               # same event_id seen before
        return "duplicate", r
    return "accepted", r


# --------------------------------------------------------------------------
# Analyzer
# --------------------------------------------------------------------------
def analyze(conn, strategy=None):
    sql = "SELECT r_multiple FROM trades"
    args = ()
    if strategy:
        sql += " WHERE strategy = ?"
        args = (strategy,)
    rs = [row["r_multiple"] for row in conn.execute(sql + " ORDER BY id", args)]
    if not rs:
        return None

    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r < 0]
    gross_win, gross_loss = sum(wins), -sum(losses)

    equity = peak = max_dd = 0.0
    streak = max_streak = 0
    for r in rs:
        equity += r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        streak = streak + 1 if r < 0 else 0
        max_streak = max(max_streak, streak)

    sd = statistics.stdev(rs) if len(rs) > 1 else 0.0
    mean = statistics.fmean(rs)
    return {
        "trades": len(rs),
        "win_rate": len(wins) / len(rs),
        "avg_win_r": statistics.fmean(wins) if wins else 0.0,
        "avg_loss_r": statistics.fmean(losses) if losses else 0.0,
        "expectancy_r": mean,
        "profit_factor": gross_win / gross_loss if gross_loss else math.inf,
        "total_r": sum(rs),
        "max_drawdown_r": max_dd,
        "max_losing_streak": max_streak,
        "sqn": (mean / sd) * math.sqrt(len(rs)) if sd else 0.0,
        "rs": rs,
    }


BUCKETS = [
    ("<= -1.5R", -math.inf, -1.5),
    ("-1.5 to -0.5R", -1.5, -0.5),
    ("-0.5 to 0.5R", -0.5, 0.5),
    ("0.5 to 1.5R", 0.5, 1.5),
    ("1.5 to 2.5R", 1.5, 2.5),
    (">= 2.5R", 2.5, math.inf),
]


def print_report(stats, title="R-MULTIPLE REPORT"):
    if not stats:
        print("No trades in journal yet.")
        return
    pf = "inf" if math.isinf(stats["profit_factor"]) else f"{stats['profit_factor']:.2f}"
    print(f"\n=== {title} ===")
    print(f"Trades            : {stats['trades']}")
    print(f"Win rate          : {stats['win_rate']:.1%}")
    print(f"Avg win / loss    : {stats['avg_win_r']:+.2f}R / {stats['avg_loss_r']:+.2f}R")
    print(f"Expectancy        : {stats['expectancy_r']:+.3f}R per trade")
    print(f"Profit factor     : {pf}")
    print(f"Total             : {stats['total_r']:+.2f}R")
    print(f"Max drawdown      : {stats['max_drawdown_r']:.2f}R")
    print(f"Max losing streak : {stats['max_losing_streak']}")
    print(f"SQN               : {stats['sqn']:.2f}")
    print("\nR distribution:")
    for label, lo, hi in BUCKETS:
        n = sum(1 for r in stats["rs"] if lo <= r < hi)
        print(f"  {label:>14} | {'#' * n} {n}")


# --------------------------------------------------------------------------
# Synthetic demo data (fictional instrument, fictional prices)
# --------------------------------------------------------------------------
def seed_demo(conn, n=60, seed=7):
    rng = random.Random(seed)
    t = datetime(2026, 1, 5, 9, 15, tzinfo=timezone.utc)
    added = dupes = 0
    for i in range(n):
        side = rng.choice(["long", "short"])
        entry = round(rng.uniform(22000, 24000), 2)
        risk_pts = round(rng.uniform(25, 60), 2)
        stop = entry - risk_pts if side == "long" else entry + risk_pts
        r = rng.uniform(1.2, 3.0) if rng.random() < 0.42 else -rng.uniform(0.6, 1.05)
        move = r * risk_pts
        exit_ = round(entry + move if side == "long" else entry - move, 2)
        t += timedelta(hours=rng.randint(4, 30))
        status, _ = record_trade(
            conn,
            strategy=rng.choice(["demo-breakout", "demo-meanrev"]),
            symbol="DEMO_INDEX", side=side,
            entry=entry, stop=round(stop, 2), exit=exit_, qty=rng.choice([25, 50, 75]),
            event_id=f"demo-{i:03d}", received_at=t.isoformat(timespec="seconds"),
        )
        added += status == "accepted"
        dupes += status == "duplicate"
    return added, dupes


# --------------------------------------------------------------------------
# Webhook receiver (FastAPI is only needed for `serve`)
# --------------------------------------------------------------------------
try:
    from fastapi import FastAPI, HTTPException
    from pydantic import BaseModel, Field

    class TradeIn(BaseModel):
        secret: str
        strategy: str = Field(min_length=1, max_length=64)
        symbol: str = Field(min_length=1, max_length=32)
        side: Literal["long", "short"]
        entry: float = Field(gt=0)
        stop: float = Field(gt=0)
        exit: float = Field(gt=0)
        qty: float = Field(gt=0)
        event_id: Optional[str] = Field(default=None, max_length=64)

    app = FastAPI(title="Trade Journal Webhook")

    from fastapi.responses import HTMLResponse

    @app.get("/", response_class=HTMLResponse)
    def dashboard(strategy: Optional[str] = None):
        with closing(connect()) as conn:
            stats = analyze(conn, strategy=strategy)
            sql = "SELECT id, received_at, strategy, symbol, side, entry_price, stop_price, exit_price, qty, pnl, r_multiple FROM trades"
            args = ()
            if strategy:
                sql += " WHERE strategy = ?"
                args = (strategy,)
            rows = conn.execute(sql + " ORDER BY id DESC LIMIT 30", args).fetchall()
            strategies = [r["strategy"] for r in conn.execute("SELECT DISTINCT strategy FROM trades ORDER BY strategy").fetchall()]

        opts = '<option value="">All Strategies</option>' + "".join(
            f'<option value="{s}" {"selected" if s == strategy else ""}>{s}</option>' for s in strategies
        )
        if stats:
            pf = "∞" if math.isinf(stats["profit_factor"]) else f'{stats["profit_factor"]:.2f}'
            exp_cls = "green" if stats["expectancy_r"] >= 0 else "red"
            tot_cls = "green" if stats["total_r"] >= 0 else "red"
            cards = f"""
            <div class="grid">
              <div class="stat"><small>Trades</small><strong>{stats["trades"]}</strong></div>
              <div class="stat"><small>Win Rate</small><strong>{stats["win_rate"]:.1%}</strong></div>
              <div class="stat"><small>Expectancy</small><strong class="{exp_cls}">{stats["expectancy_r"]:+.3f}R</strong></div>
              <div class="stat"><small>Total R</small><strong class="{tot_cls}">{stats["total_r"]:+.2f}R</strong></div>
              <div class="stat"><small>Profit Factor</small><strong>{pf}</strong></div>
              <div class="stat"><small>Max DD / SQN</small><strong>{stats["max_drawdown_r"]:.2f}R / {stats["sqn"]:.2f}</strong></div>
            </div>"""
        else:
            cards = '<div class="card">No trades logged yet. Send a POST to /webhook or run demo.</div>'

        tr_html = "".join(
            f'<tr><td>{r["symbol"]}</td><td>{r["strategy"]}</td><td>{r["side"].upper()}</td>'
            f'<td>{r["entry_price"]} → {r["exit_price"]}</td>'
            f'<td class="{"green" if r["r_multiple"] >= 0 else "red"}">{r["r_multiple"]:+.2f}R</td></tr>'
            for r in rows
        ) or '<tr><td colspan="5">No trades recorded yet.</td></tr>'

        return f"""<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>TV Trade Journal — R-Multiple Analytics</title><style>
        body{{background:#0b0f17;color:#e6edf3;font-family:system-ui,sans-serif;margin:0;padding:14px;max-width:820px;margin:auto}}
        .top{{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}}
        select{{background:#161b22;color:#e6edf3;border:1px solid #30363d;padding:8px;border-radius:8px}}
        .grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;margin-bottom:14px}}
        .stat,.card{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:12px}}
        .stat small{{display:block;color:#8b949e;font-size:12px}}.stat strong{{font-size:18px}}
        .green{{color:#3fb950}}.red{{color:#f85149}}
        table{{width:100%;border-collapse:collapse;font-size:13px}}
        th,td{{text-align:left;padding:8px 6px;border-bottom:1px solid #21262d}}th{{color:#8b949e}}
        </style></head><body>
        <div class="top"><h3>TV Trade Journal</h3>
        <form method="get"><select name="strategy" onchange="this.form.submit()">{opts}</select></form></div>
        {cards}
        <div class="card"><table><thead><tr><th>Symbol</th><th>Strategy</th><th>Side</th><th>Entry → Exit</th><th>R</th></tr></thead>
        <tbody>{tr_html}</tbody></table></div></body></html>"""

    @app.get("/health")
    def health():
        with closing(connect()) as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    @app.post("/webhook")
    def webhook(t: TradeIn):
        # TradingView cannot send custom headers, so the shared secret lives in the body.
        if not WEBHOOK_SECRET or not hmac.compare_digest(t.secret, WEBHOOK_SECRET):
            with closing(connect()) as conn:
                audit(conn, t.event_id, "rejected", "bad secret")
            raise HTTPException(status_code=401, detail="unauthorized")
        with closing(connect()) as conn:
            try:
                status, r = record_trade(
                    conn, strategy=t.strategy, symbol=t.symbol, side=t.side,
                    entry=t.entry, stop=t.stop, exit=t.exit, qty=t.qty,
                    event_id=t.event_id,
                )
            except ValueError as exc:
                audit(conn, t.event_id, "rejected", str(exc))
                raise HTTPException(status_code=422, detail=str(exc))
            audit(conn, t.event_id, status, f"{t.symbol} {t.side} r={r:.2f}")
        return {"status": status, "r_multiple": round(r, 3)}

except ImportError:
    app = None


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("command", choices=["demo", "report", "serve"])
    ap.add_argument("--db", default=None, help="SQLite path (default: $JOURNAL_DB or journal.db)")
    ap.add_argument("--strategy", default=None, help="filter report by strategy")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()

    if args.command == "serve":
        if app is None:
            sys.exit("Install deps first: pip install fastapi uvicorn")
        if not WEBHOOK_SECRET:
            sys.exit("Set WEBHOOK_SECRET before serving (refusing to run unauthenticated).")
        import uvicorn
        uvicorn.run(app, host="0.0.0.0", port=args.port)
        return

    path = args.db or ("demo_journal.db" if args.command == "demo" else None)
    with closing(connect(path)) as conn:
        if args.command == "demo":
            added, dupes = seed_demo(conn)
            print(f"Seeded {added} synthetic trades ({dupes} duplicates ignored).")
            added, dupes = seed_demo(conn)       # replay: proves idempotency
            print(f"Replayed same feed: {added} new, {dupes} duplicates ignored.")
        print_report(analyze(conn, args.strategy))


if __name__ == "__main__":
    main()
