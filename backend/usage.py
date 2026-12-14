"""AI の利用量（トークン数）と、その概算費用を記録・集計する。

呼び出しのたびに data/ai_usage.csv に1行足す。運用コストを実績で確かめるため。
集計: .venv\\Scripts\\python.exe -m backend.usage [--month 2026-12]
"""

import argparse
import csv
import os
from collections import defaultdict
from datetime import datetime

from . import store

USAGE_FILE = store.DATA_DIR / "ai_usage.csv"
COLUMNS = ["日時", "作業", "モデル", "入力", "出力", "キャッシュ書き込み", "キャッシュ読み出し", "概算（円）"]

# 100万トークンあたりの料金（ドル）：入力、出力、キャッシュの読み出し。書き込みは入力の 1.25 倍（5分）
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-opus-4-8": (5.0, 25.0, 0.50),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
}
HAIKU_LONG = (0.50, 2.50, 0.05)  # Haiku 5.5 は、1回に送る量が 10万トークンを超えると高くなる


def yen_rate() -> float:
    return float(os.getenv("USD_JPY", "150"))


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0) -> float | None:
    """概算の費用（ドル）。料金表に無いモデルは None。"""
    price = PRICES.get(model)
    if price is None:
        return None
    if model == "claude-haiku-5-5" and input_tokens + cache_write + cache_read > 100_000:
        price = HAIKU_LONG
    p_in, p_out, p_read = price
    return (input_tokens * p_in + cache_write * p_in * 1.25 + cache_read * p_read + output_tokens * p_out) / 1_000_000


def record(task: str, response) -> None:
    """1回の呼び出しの利用量を記録する。記録に失敗しても、本来の処理は止めない。"""
    try:
        u = response.usage
        values = [u.input_tokens or 0, u.output_tokens or 0,
                  getattr(u, "cache_creation_input_tokens", 0) or 0, getattr(u, "cache_read_input_tokens", 0) or 0]
        usd = cost_usd(response.model, *values[:2], *values[2:])
        new = not USAGE_FILE.exists()
        with USAGE_FILE.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
            writer = csv.writer(f)
            if new:
                writer.writerow(COLUMNS)
            writer.writerow([datetime.now().isoformat(timespec="seconds"), task, response.model, *values,
                             "" if usd is None else round(usd * yen_rate(), 2)])
    except Exception:  # noqa: BLE001  記録はおまけなので、どんな失敗でも本来の処理を優先する
        pass


def summarize(month: str = "") -> None:
    if not USAGE_FILE.exists():
        print("まだ記録がありません（AI を使うと data/ai_usage.csv に記録されます）")
        return
    totals = defaultdict(lambda: [0, 0, 0.0])  # 回数、トークン、円
    with USAGE_FILE.open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if month and not row["日時"].startswith(month):
                continue
            key = (row["日時"][:7], row["作業"], row["モデル"])
            totals[key][0] += 1
            totals[key][1] += sum(int(row[c] or 0) for c in COLUMNS[3:7])
            totals[key][2] += float(row["概算（円）"] or 0)
    print(f"{'月':8} {'作業':10} {'モデル':20} {'回数':>5} {'トークン':>12} {'概算（円）':>10}")
    months = defaultdict(float)
    for (m, task, model), (n, tokens, yen) in sorted(totals.items()):
        print(f"{m:8} {task:10} {model:20} {n:>5} {tokens:>12,} {yen:>10,.0f}")
        months[m] += yen
    for m, yen in sorted(months.items()):
        print(f"{m} の合計: 約 {yen:,.0f} 円（1ドル={yen_rate():.0f}円で計算）")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI の利用量と概算費用を集計する")
    parser.add_argument("--month", default="", help="この月だけ集計する（例: 2026-12）")
    summarize(parser.parse_args().month)
