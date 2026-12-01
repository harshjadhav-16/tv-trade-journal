import sqlite3, subprocess
from pathlib import Path
from datetime import datetime, timezone

db = Path.home() / "tv-trade-journal" / "journal.db"
out = Path.home() / "tv-trade-journal" / "PERFORMANCE.md"
if not db.exists():
    raise SystemExit("No journal.db yet")

conn = sqlite3.connect(db)
rows = conn.execute("SELECT strategy, COUNT(*), SUM(CASE WHEN r_multiple > 0 THEN 1 ELSE 0 END), ROUND(AVG(r_multiple), 3), ROUND(SUM(r_multiple), 2) FROM trades GROUP BY strategy").fetchall()
lines = [
    "# Live Strategy Performance (Auto-Updated by JARVIS)",
    f"_Last synced: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}_",
    "",
    "| Strategy | Trades | Wins | Expectancy (R) | Total R |",
    "| :--- | :---: | :---: | :---: | :---: |",
]
for strat, cnt, wins, exp_r, tot_r in rows:
    lines.append(f"| {strat} | {cnt} | {wins} | {exp_r:+.3f}R | {tot_r:+.2f}R |")
if not rows:
    lines.append("| _Awaiting closed trades_ | 0 | 0 | 0.000R | 0.00R |")

out.write_text("\n".join(lines) + "\n")
subprocess.run(["git", "-C", str(out.parent), "add", ".github/FUNDING.yml", "PERFORMANCE.md"], check=False)
subprocess.run(["git", "-C", str(out.parent), "commit", "-m", "Auto-sync live R-multiple stats"], check=False)
subprocess.run(["git", "-C", str(out.parent), "push"], check=False)
