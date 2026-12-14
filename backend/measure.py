"""本物の議事録で、モデルごとの費用と読み取りの品質を確かめる（API キーが必要）。

使い方（ai-Rijicho-hosa フォルダで）:
  # 1. AI に送る量を数えて、モデルごとの費用を見積もる（トークンを数えるだけなので無料）
  .venv\\Scripts\\python.exe -m backend.measure tokens "C:\\議事録のサンプル"

  # 2. 実際に複数のモデルで読み取らせて、結果を並べた CSV を作る（API の利用料がかかる。登録はしない）
  .venv\\Scripts\\python.exe -m backend.measure compare "C:\\議事録のサンプル" --limit 5

  # 3. これまでの実際の利用量と費用を集計する
  .venv\\Scripts\\python.exe -m backend.measure usage
"""

import argparse
import csv
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pymupdf

from . import ai, importer, store, usage

MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
# 出力の量はやってみないと分からないので、目安を置く（考える分を含む）
OUTPUT_TEXT = 1_500        # Word・Excel：索引だけ
OUTPUT_PER_PAGE = 2_500    # 紙の議事録：1ページの文字起こし＋索引


def _files(folder: Path, limit: int) -> list[Path]:
    files = sorted(p for p in folder.rglob("*") if p.is_file() and importer.is_supported(p.name)
                   and not p.name.startswith(("~$", ".")))
    return files[:limit] if limit else files


def _pages(data: bytes, media_type: str) -> int:
    if media_type == "application/pdf":
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            return pdf.page_count
    return 1


def _request_body(data: bytes, media_type: str, name: str) -> dict:
    """extract_minutes と同じ形の依頼（数えるため）。"""
    return {"system": ai.MINUTES_SYSTEM, "messages": [{"role": "user", "content": [
        ai.file_block(data, media_type),
        {"type": "text", "text": f"ファイル名: {name}\n会議の分類: {'、'.join(store.meeting_categories())}\n\n"
                                 "この議事録の情報を取り出してください。"}]}]}


def cmd_tokens(folder: Path, limit: int) -> None:
    rate = usage.yen_rate()
    totals = {m: 0.0 for m in MODELS}
    print(f"{'ファイル':40} {'入力トークン':>10} " + " ".join(f"{m.split('-')[1]:>8}" for m in MODELS) + "  （円・1件）")
    files = _files(folder, limit)
    for path in files:
        try:
            data, media_type, _ = importer.to_ai_input(path.read_bytes(), path.suffix.lower())
        except importer.ImportFileError as e:
            print(f"{path.name[:40]:40} 読めません: {e}")
            continue
        body = _request_body(data, media_type, path.name)
        output = OUTPUT_TEXT if media_type == "text/plain" else OUTPUT_PER_PAGE * _pages(data, media_type)
        costs = []
        for model in MODELS:
            tokens = ai.client().messages.count_tokens(model=model, **body).input_tokens
            yen = usage.cost_usd(model, tokens, output) * rate
            totals[model] += yen
            costs.append(yen)
        print(f"{path.name[:40]:40} {tokens:>10,} " + " ".join(f"{c:>8.2f}" for c in costs))
    if files:
        print(f"\n{len(files)} 件の合計（円）: " + "、".join(f"{m}: {totals[m]:,.1f}" for m in MODELS))
        print(f"1件あたり平均（円）: " + "、".join(f"{m}: {totals[m] / len(files):,.2f}" for m in MODELS))
        print(f"※ 出力の量は目安（Word・Excel {OUTPUT_TEXT:,}、紙 1ページ {OUTPUT_PER_PAGE:,} トークン）。"
              "1ドル={rate:.0f}円。実際の量は compare で確かめられます")


def cmd_compare(folder: Path, limit: int, models: list[str], yes: bool) -> None:
    files = _files(folder, limit)
    if not files:
        print("対象のファイルがありません")
        return
    if not yes:
        answer = input(f"{len(files)} 件を {len(models)} つのモデルで読み取ります（API の利用料がかかります。登録はしません）。続けますか？ [y/N]: ")
        if answer.strip().lower() not in ("y", "yes"):
            print("中止しました")
            return
    out = store.DATA_DIR / f"model_compare_{datetime.now():%Y%m%d_%H%M%S}.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["ファイル", "モデル", "秒", "概算（円）", "会議名", "開催日", "表題", "議題", "決定事項", "要約", "本文（先頭300字）"])
        for path in files:
            try:
                data, media_type, _ = importer.to_ai_input(path.read_bytes(), path.suffix.lower())
            except importer.ImportFileError as e:
                writer.writerow([path.name, "", "", "", f"読めません: {e}"])
                continue
            for model in models:
                os.environ["AI_MODEL_IMPORT"] = model  # このモデルで読み取らせる
                before = _usage_rows()
                started = time.monotonic()
                try:
                    info = ai.extract_minutes(data, media_type, path.name, store.meeting_categories())
                except Exception as e:  # noqa: BLE001  1件の失敗で比較全体を止めない
                    writer.writerow([path.name, model, "", "", f"失敗: {e}"])
                    continue
                seconds = time.monotonic() - started
                yen = sum(float(r["概算（円）"] or 0) for r in _usage_rows()[len(before):])
                writer.writerow([path.name, model, f"{seconds:.0f}", f"{yen:.2f}", info.meeting_name, info.meeting_date,
                                 info.title, "\n".join(info.agenda), "\n".join(info.decisions), info.summary,
                                 info.full_text[:300]])
                f.flush()
                print(f"{path.name} / {model}: {info.meeting_name}・{info.meeting_date or '日付不明'}・{info.title}（{seconds:.0f}秒・約{yen:.1f}円）")
    print(f"\n結果: {out}\n同じファイルの行を見比べて、会議名・日付・決定事項・本文の読み取りが正しいかを確かめてください。")


def _usage_rows() -> list[dict]:
    if not usage.USAGE_FILE.exists():
        return []
    with usage.USAGE_FILE.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def main() -> int:
    parser = argparse.ArgumentParser(description="モデルごとの費用と読み取りの品質を確かめる")
    sub = parser.add_subparsers(dest="command", required=True)
    t = sub.add_parser("tokens", help="AI に送る量を数えて費用を見積もる（無料）")
    t.add_argument("folder", type=Path)
    t.add_argument("--limit", type=int, default=20)
    c = sub.add_parser("compare", help="実際に複数のモデルで読み取って比べる（有料）")
    c.add_argument("folder", type=Path)
    c.add_argument("--limit", type=int, default=5)
    c.add_argument("--models", default=",".join(MODELS), help="比べるモデル（カンマ区切り）")
    c.add_argument("--yes", action="store_true", help="確認を省く")
    u = sub.add_parser("usage", help="実際の利用量と費用を集計する")
    u.add_argument("--month", default="")
    args = parser.parse_args()

    if args.command == "usage":
        usage.summarize(args.month)
        return 0
    if ai.is_demo_mode():
        print("API キーが設定されていません（.env の ANTHROPIC_API_KEY）。設定してから実行してください")
        return 1
    if not args.folder.is_dir():
        print(f"フォルダが見つかりません: {args.folder}")
        return 1
    store.init()
    if args.command == "tokens":
        cmd_tokens(args.folder, args.limit)
    else:
        cmd_compare(args.folder, args.limit, [m.strip() for m in args.models.split(",") if m.strip()], args.yes)
    return 0


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    sys.exit(main())
