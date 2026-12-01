# TradingView Webhook → SQLite Trade Journal & R-Multiple Analyzer

A small, dependency-light Python service that receives **closed-trade alerts from TradingView**, stores them in **SQLite (WAL)**, and reports **R-multiple statistics** (expectancy, profit factor, drawdown, distribution).

> **Software tooling only.** This project records trades you send it and computes statistics. It does not generate signals, give advice, manage accounts, or place orders. All data in this repo is synthetic.

## What it does

```
TradingView alert ──HTTPS POST──▶ /webhook (FastAPI + Pydantic)
                                     │ validate · auth · idempotency
                                     ▼
                             SQLite (WAL) ── trades + audit_log
                                     │
                                     ▼
                          journal.py report  →  R-multiple analytics
```

- **Validated input**: Pydantic rejects malformed payloads (422) before anything touches the database.
- **Shared-secret auth**: constant-time comparison; the server refuses to start without `WEBHOOK_SECRET`.
- **Idempotent**: TradingView can retry. A repeated `event_id` is stored once and acknowledged as `duplicate`.
- **Audit log**: every accepted, duplicate and rejected request is recorded.
- **Analytics**: win rate, average win/loss in R, expectancy, profit factor, max drawdown (R), losing streak, SQN, text histogram.

## Quickstart (demo, no TradingView needed)

```bash
pip install -r requirements.txt   # only needed for `serve`
python journal.py demo
```

The demo seeds 60 synthetic trades on a fictional instrument, replays the same feed to prove duplicates are ignored, and prints a report:

```
Seeded 60 synthetic trades (0 duplicates ignored).
Replayed same feed: 0 new, 60 duplicates ignored.

=== R-MULTIPLE REPORT ===
Trades            : 60
Win rate          : 46.7%
Avg win / loss    : +2.00R / -0.83R
Expectancy        : +0.489R per trade
Profit factor     : 2.11
Total             : +29.36R
Max drawdown      : 5.19R
Max losing streak : 6
SQN               : 2.57

R distribution:
        <= -1.5R |  0
   -1.5 to -0.5R | ################################ 32
    -0.5 to 0.5R |  0
     0.5 to 1.5R | ###### 6
     1.5 to 2.5R | ################ 16
         >= 2.5R | ###### 6
```

*(Synthetic data — these numbers say nothing about any real strategy.)*

## Run the webhook receiver

```bash
export WEBHOOK_SECRET="a-long-random-string"
python journal.py serve --port 8000

# test it
curl -X POST localhost:8000/webhook -H "Content-Type: application/json" -d '{
  "secret": "a-long-random-string",
  "strategy": "demo-breakout", "symbol": "DEMO_INDEX", "side": "long",
  "entry": 23000, "stop": 22960, "exit": 23100, "qty": 50,
  "event_id": "demo-order-0001"
}'
# {"status":"accepted","r_multiple":2.5}   (send it again → "duplicate")

python journal.py report --strategy demo-breakout
```

## Payload

| Field | Type | Notes |
|---|---|---|
| `secret` | string | must match `WEBHOOK_SECRET` |
| `strategy`, `symbol` | string | free-text labels |
| `side` | `long` \| `short` | |
| `entry`, `stop`, `exit` | number > 0 | `stop` must be below entry for longs, above for shorts |
| `qty` | number > 0 | |
| `event_id` | string, optional | idempotency key; if omitted, a hash of the fields is used |

**R-multiple** = (exit − entry) ÷ |entry − stop| for longs (reversed for shorts). A 2R trade made twice its initial risk; a −1R trade lost exactly its planned risk. **Profit factor** here is the sum of winning R ÷ the sum of losing R.

## Connecting TradingView

1. Create an alert on your strategy/script and enable **Webhook URL** (TradingView requires a plan that supports webhook alerts — check their current requirements).
2. Point it at `https://your-host/webhook`. TradingView only posts to standard HTTPS/HTTP ports, so put the service behind a reverse proxy or tunnel with a public URL.
3. Build the alert message as JSON in Pine (e.g. with `str.tostring`) so it carries entry, stop and exit. TradingView can't send custom headers, which is why the secret travels in the body.

## Design notes

- **SQLite WAL** gives concurrent readers while a single writer inserts; plenty for alert-volume traffic, zero ops overhead.
- **Idempotency by `UNIQUE(event_id)`** is enforced by the database, not by application code, so retries and races are safe.
- **Money math stays honest**: R-multiples come from the stated stop, so the analyzer measures *your* risk discipline, not just PnL.
- Single file (`journal.py`) by design — easy to read, easy to adapt to a client's schema.

## Extending (typical client asks)

Telegram/Discord confirmations on each trade · CSV/Google Sheets export · per-strategy dashboards · position-sizing from a fixed risk % · Docker/systemd deployment.

## License / disclaimer

MIT. For education and tooling purposes only. Not investment advice; no signals are provided or implied.

---

## Live Performance & Custom Trading Automation

- **Live Auto-Synced Strategy Stats:** Check [`PERFORMANCE.md`](./PERFORMANCE.md) for daily R-multiple and expectancy metrics updated automatically by our execution engine.
- **Need a Custom TradingView Webhook Bot or Broker Bridge?**
  - Hire me on **Fiverr** or **Upwork** (`harshjadhav-16`) for custom FastAPI webhook receivers, R-multiple analytics dashboards, and FYERS / Zerodha / broker API execution setups.
- **Support Open-Source Development:** Click the **Sponsor** button at the top of this repository or check [`.github/FUNDING.yml`](./.github/FUNDING.yml).

- **Get the Ready-to-Deploy Pro Kit:** [https://webdealharsh.gumroad.com/l/vcbzxs](https://webdealharsh.gumroad.com/l/vcbzxs)
