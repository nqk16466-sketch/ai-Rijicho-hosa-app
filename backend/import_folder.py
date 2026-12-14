"""フォルダ内の議事録をまとめて取り込む。

使い方（リポジトリのフォルダで実行）:
    .venv\\Scripts\\python.exe -m backend.import_folder "D:\\議事録"             # 取り込む（実行前に確認あり）
    .venv\\Scripts\\python.exe -m backend.import_folder "D:\\議事録" --dry-run   # 取り込まずに、対象の一覧だけ確認
    .venv\\Scripts\\python.exe -m backend.import_folder "D:\\議事録" --limit 3   # 最初の3件だけ試す
    .venv\\Scripts\\python.exe -m backend.import_folder "D:\\議事録" --group-images  # 同じフォルダの写真を1つの議事録に

- サブフォルダの中も探す。対応形式は PDF・画像・テキスト・Word（.docx）・Excel（.xlsx）。
- 同じ内容のファイルは二重に取り込まない。途中で止まっても、もう一度実行すれば続きから進む。
- 1件ずつ結果を記録し、data/import_report_日時.csv（Excel で開ける）に一覧を書き出す。
- 失敗したファイルは飛ばして次に進む。API キーの誤りなど、全件が失敗する問題のときだけ止まる。
"""

import argparse
import csv
import logging
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import anthropic
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from . import ai, importer, store  # noqa: E402  .env を読んでから読み込む

logger = logging.getLogger("import_folder")


def setup_logging(log_path: Path) -> None:
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    logger.setLevel(logging.INFO)
    for handler in (logging.StreamHandler(sys.stdout), logging.FileHandler(log_path, encoding="utf-8")):
        handler.setFormatter(formatter)
        logger.addHandler(handler)


def find_files(folder: Path) -> tuple[list[Path], list[Path]]:
    """取り込む候補と、対応していないファイルに分ける（Office の一時ファイル・隠しファイルは無視）。"""
    targets, others = [], []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.name.startswith(("~$", ".")) or path.name.lower() == "thumbs.db":
            continue
        (targets if importer.is_supported(path.name) or path.suffix.lower() in importer.OLD_FORMATS
         else others).append(path)
    return targets, others


def main() -> int:
    parser = argparse.ArgumentParser(description="フォルダ内の議事録をまとめて取り込む")
    parser.add_argument("folder", type=Path, help="議事録が入っているフォルダ")
    parser.add_argument("--dry-run", action="store_true", help="取り込まずに、対象の一覧と件数だけ表示する")
    parser.add_argument("--limit", type=int, default=None, help="最初の N 件だけ取り込む（試しに動かすとき）")
    parser.add_argument("--yes", action="store_true", help="実行前の確認を省く")
    parser.add_argument("--group-images", action="store_true",
                        help="同じフォルダの写真を、ファイル名の順をページ順として1つの議事録にまとめる")
    args = parser.parse_args()

    if not args.folder.is_dir():
        print(f"フォルダが見つかりません: {args.folder}")
        return 1

    store.init()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    setup_logging(store.DATA_DIR / f"import_{stamp}.log")

    targets, others = find_files(args.folder)

    # 取り込む単位（1件の議事録になるファイルのまとまり）を作る
    units: list[list[Path]] = []
    if args.group_images:
        # 同じフォルダの写真は、ファイル名の順をページ順として1つの議事録にまとめる
        groups: dict[Path, list[Path]] = {}
        for path in targets:
            if importer.is_image(path.name):
                groups.setdefault(path.parent, []).append(path)
            else:
                units.append([path])
        units += [sorted(paths, key=lambda p: importer.natural_key(p.name)) for paths in groups.values()]
        units.sort(key=lambda u: str(u[0]))
    else:
        units = [[path] for path in targets]
    if args.limit is not None:
        units = units[: args.limit]

    def label(unit: list[Path]) -> str:
        if len(unit) == 1:
            return str(unit[0].relative_to(args.folder))
        return f"{unit[0].parent.relative_to(args.folder)}\\（写真 {len(unit)} 枚：{unit[0].name}〜{unit[-1].name}）"

    # 取り込み済みかどうかを先に調べて、件数を見せる（中身はメモリに抱えず、取り込むときに読み直す）
    plan = []  # (まとまり, 状態, 理由)  状態は new（新規）/ done（取り込み済み）/ error（取り込めない）
    for unit in units:
        try:
            datas = []
            for path in unit:
                data = path.read_bytes()
                importer.check(path.name, data)  # 形式・大きさの問題は、ここで分かるようにする
                datas.append(data)
            digest = importer.pages_hash(datas) if len(unit) > 1 else importer.file_hash(datas[0])
            done = store.find_by_hash(digest)
        except importer.ImportFileError as e:
            plan.append((unit, "error", str(e)))
            continue
        except OSError as e:
            plan.append((unit, "error", f"読めません: {e}"))
            continue
        plan.append((unit, "done", "取り込み済み") if done else (unit, "new", ""))
    new_count = sum(1 for _, state, _ in plan if state == "new")

    by_type = Counter(p.suffix.lower() for unit in units for p in unit)
    logger.info("フォルダ: %s", args.folder)
    logger.info("対象: %d 件の議事録（ファイル %s）／うち取り込み済み: %d 件／取り込めない: %d 件／新しく取り込む: %d 件",
                len(units), "、".join(f"{k} {v}件" for k, v in sorted(by_type.items())),
                sum(1 for _, state, _ in plan if state == "done"),
                sum(1 for _, state, _ in plan if state == "error"), new_count)
    if args.group_images:
        logger.info("同じフォルダの写真は、ファイル名の順をページ順として1つの議事録にまとめます")
    if others:
        logger.info("対応していない形式のため対象外: %d 件（例: %s）", len(others), others[0].name)
    mode = "デモモード（AI は呼ばず、見本の結果で登録します）" if ai.is_demo_mode() else f"AI（{ai.model_for('import')}）で読み取ります"
    logger.info("動作: %s", mode)

    if args.dry_run:
        for unit, state, note in plan:
            print(f"  {'○' if state == 'new' else '－'} {label(unit)}  {note}")
        logger.info("--dry-run のため取り込んでいません")
        return 0
    if new_count == 0:
        logger.info("新しく取り込むファイルはありません")
        return 0
    if not args.yes and not ai.is_demo_mode():
        answer = input(f"{new_count} 件を AI で読み取ります（API の利用料がかかります）。続けますか？ [y/N]: ")
        if answer.strip().lower() not in ("y", "yes"):
            logger.info("中止しました")
            return 0

    report_path = store.DATA_DIR / f"import_report_{stamp}.csv"
    results = Counter()
    started = time.monotonic()
    with report_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["結果", "ファイル", "会議名", "開催日", "表題", "理由・備考"])
        for i, (unit, state, note) in enumerate(plan, start=1):
            rel = label(unit)
            if state != "new":
                result = "失敗" if state == "error" else "取り込み済み"
                results[result] += 1
                writer.writerow([result, rel, "", "", "", note])
                continue
            try:
                if len(unit) > 1:
                    doc, created, note = importer.import_minutes_pages([(p.read_bytes(), p.name) for p in unit])
                else:
                    doc, created, note = importer.import_minutes(unit[0].read_bytes(), unit[0].name)
            except anthropic.AuthenticationError:
                logger.error("Claude API の認証に失敗しました。.env の ANTHROPIC_API_KEY を確認してください。中止します")
                writer.writerow(["失敗", rel, "", "", "", "API の認証に失敗（中止）"])
                return 1
            except (importer.ImportFileError, ai.AIRefusedError, anthropic.APIError, OSError) as e:
                results["失敗"] += 1
                logger.warning("[%d/%d] 失敗: %s（%s）", i, len(plan), rel, e)
                writer.writerow(["失敗", rel, "", "", "", str(e)])
                f.flush()
                continue
            results["取り込み" if created else "取り込み済み"] += 1
            logger.info("[%d/%d] %s → %s／%s（%s）%s", i, len(plan), rel, doc["meeting_name"], doc["title"],
                        doc["meeting_date"] or "日付不明", f"　※{note}" if note else "")
            writer.writerow(["取り込み" if created else "取り込み済み", rel, doc["meeting_name"],
                             doc["meeting_date"], doc["title"], note])
            f.flush()  # 途中で止まっても、そこまでの結果が残るように

    minutes = (time.monotonic() - started) / 60
    logger.info("完了: 取り込み %d 件／取り込み済み %d 件／失敗 %d 件（%.1f 分）",
                results["取り込み"], results["取り込み済み"], results["失敗"], minutes)
    logger.info("結果の一覧: %s", report_path)
    if results["失敗"]:
        logger.info("失敗したファイルは、一覧の「理由」を見て直してから、もう一度実行してください（取り込み済みの分は飛ばします）")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n中断しました。もう一度実行すると、取り込み済みの分を飛ばして続きから進みます。")
        sys.exit(130)
