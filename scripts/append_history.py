"""把当日汇总写入 history/summary-YYYY.csv（幂等：同日重跑覆盖当天行）。

GitHub Actions 每日运行后执行；本地也可手动运行。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "web" / "data" / "summary.json"
HIST = ROOT / "history"
FIELDS = ["date", "constellation", "launched", "in_orbit", "decayed",
          "operational", "in_shell", "gp_count", "gp_pct", "failed_launches"]


def main() -> None:
    payload = json.loads(DATA.read_text(encoding="utf-8"))
    date = payload["snapshot_date"]
    HIST.mkdir(parents=True, exist_ok=True)
    out = HIST / f"summary-{date[:7]}.csv"

    rows: list[dict] = []
    if out.exists():
        with out.open("r", encoding="utf-8", newline="") as f:
            rows = [r for r in csv.DictReader(f) if r.get("date") != date]
    for c in payload["constellations"]:
        rows.append({
            "date": date,
            "constellation": c["id"],
            "launched": c["launched"],
            "in_orbit": c["in_orbit"],
            "decayed": c["decayed"],
            "operational": c.get("operational", 0),
            "in_shell": c.get("in_shell", 0),
            "gp_count": c.get("gp_count", 0),
            "gp_pct": c.get("gp_pct", 0),
            "failed_launches": c.get("failed_launches", 0),
        })
    rows.sort(key=lambda r: (r["date"], r["constellation"]))
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"history: {date} -> {out} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
