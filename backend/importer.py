"""議事録ファイルの取り込み（画面からのアップロードと、フォルダの一括取り込みで共通）。

- PDF・画像は AI に渡して読み取らせる。大きすぎる PDF・写真、iPhone の HEIC 形式、
  横向きの写真は、compress.py で自動的に送れる形に直す（元のファイルはそのまま保管）。
- Word（.docx）・Excel（.xlsx）は、本文と表を文字に取り出してから AI に渡す
  （Claude API は Word・Excel を直接は受け付けないため）。
- 同じ内容のファイル（ハッシュ値が同じ）は二重に取り込まない。
"""

import hashlib
import io
import re
from pathlib import Path

import pymupdf
from docx import Document
from docx.table import Table
from openpyxl import load_workbook

from . import ai, compress, store

MAX_FILE_BYTES = 200 * 1024 * 1024  # 受け付ける元ファイルの上限（AI に送る分は compress.py で小さくする）
MAX_TEXT_CHARS = 300_000           # 取り出した文字がこれを超えるファイルは、分けてもらう

MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
    ".heic": "image/heic", ".heif": "image/heif",  # iPhone の写真形式
    ".txt": "text/plain", ".md": "text/plain",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
# 古い形式は読めないので、保存し直してもらう
OLD_FORMATS = {".doc": "Word で開いて「.docx」形式で保存し直してください",
               ".xls": "Excel で開いて「.xlsx」形式で保存し直してください"}


class ImportFileError(ValueError):
    """取り込めないファイル（形式・大きさ・中身の問題）。"""


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_supported(name: str) -> bool:
    return Path(name).suffix.lower() in MEDIA_TYPES


# ---------------------------------------------------------------- Word・Excel から文字を取り出す

def _table_text(table: Table) -> str:
    rows = []
    for row in table.rows:
        cells = []
        for cell in row.cells:
            text = cell.text.strip().replace("\n", " ")
            if not cells or cells[-1] != text:  # 結合セルは同じ文字が続くので1つにまとめる
                cells.append(text)
        rows.append(" | ".join(cells))
    return "\n".join(rows)


def docx_to_text(data: bytes) -> str:
    """Word の本文と表を、文書の順番どおりに取り出す（ヘッダー・フッターも含める）。"""
    doc = Document(io.BytesIO(data))
    parts = []
    for section in doc.sections[:1]:
        header = "\n".join(p.text for p in section.header.paragraphs if p.text.strip())
        if header:
            parts.append(f"［ヘッダー］{header}")
    for item in doc.iter_inner_content():
        if isinstance(item, Table):
            parts.append(_table_text(item))
        elif item.text.strip():
            parts.append(item.text)
    return "\n".join(parts)


def xlsx_to_text(data: bytes) -> str:
    """Excel の全シートを、シートごとに「列 | 列 | …」の形で取り出す（数式ではなく表示値）。"""
    wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    parts = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(values_only=True):
            values = ["" if v is None else str(v).strip() for v in row]
            while values and not values[-1]:
                values.pop()
            if any(values):
                rows.append(" | ".join(values))
        if rows:
            parts.append(f"［シート：{ws.title}］\n" + "\n".join(rows))
    wb.close()
    return "\n\n".join(parts)


def to_ai_input(data: bytes, suffix: str) -> tuple[bytes, str, str]:
    """AI に渡す形にする。戻り値は（中身, 種類, 小さくしたなどの説明）。

    Word・Excel は文字にし、PDF・写真は送れる大きさ・形式に整える。
    """
    media_type = MEDIA_TYPES[suffix]
    try:
        if media_type == "application/pdf":
            pdf, note = compress.shrink_pdf(data)
            return pdf, media_type, note
        if media_type.startswith("image/"):
            return compress.prepare_image(data)
    except compress.CompressError as e:
        raise ImportFileError(str(e))
    if suffix in (".docx", ".xlsx"):
        try:
            text = docx_to_text(data) if suffix == ".docx" else xlsx_to_text(data)
        except Exception as e:  # 壊れたファイルなど。ライブラリごとに例外が違うのでまとめて扱う
            raise ImportFileError(f"ファイルを開けませんでした（壊れているか、パスワード付きの可能性）: {type(e).__name__}")
    elif media_type == "text/plain":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ImportFileError("テキストファイルは UTF-8 で保存してください")
    if not text.strip():
        raise ImportFileError("文字が見つかりませんでした（画像だけの Word・Excel なら、PDF にしてから取り込んでください）")
    if len(text) > MAX_TEXT_CHARS:
        raise ImportFileError(f"文字が多すぎます（{len(text):,} 文字）。ファイルを分けてから取り込んでください")
    return text.encode("utf-8"), "text/plain", ""


# ---------------------------------------------------------------- 取り込み

def check(name: str, data: bytes) -> str:
    """取り込める形式・大きさか確かめ、拡張子を返す。"""
    suffix = Path(name).suffix.lower()
    if suffix in OLD_FORMATS:
        raise ImportFileError(f"古い形式（{suffix}）には対応していません。{OLD_FORMATS[suffix]}")
    if suffix not in MEDIA_TYPES:
        raise ImportFileError(f"このファイル形式（{suffix or '拡張子なし'}）には対応していません")
    if len(data) > MAX_FILE_BYTES:
        raise ImportFileError(f"ファイルが大きすぎます（{MAX_FILE_BYTES // 1024 // 1024}MB まで）。分けて取り込んでください")
    return suffix


# ---------------------------------------------------------------- 議事録以外の文書の振り分け

# 議事録の欄から取り込まれた規約・見積書・財政資料は、それぞれの種類で登録する。
# まずファイル名で見分け（AI を呼ばない）、分からなければ AI が中身で見分ける。
# 会議の言葉がファイル名にあれば議事録のまま（例: 規約改正の理事会議事録、予算案を審議した理事会）
MEETING_WORDS = ("議事録", "理事会", "総会", "会議")
NAME_RULES = [  # 上から順に調べる（「標準管理規約」を「規約」より先に）
    ("standard", ("標準管理規約", "標準規約")),
    ("estimate", ("見積",)),
    ("finance", ("決算", "予算", "収支", "長期修繕計画", "会計報告", "財務")),
    ("bylaws", ("規約", "細則", "規程", "規則", "協定")),
]
AI_TYPES = {"規約": "bylaws", "標準管理規約": "standard", "見積書": "estimate", "財政資料": "finance"}
OTHER_KINDS = ("bylaws", "standard", "finance", "estimate")


def kind_by_name(name: str) -> str | None:
    """ファイル名から、議事録以外の種類（bylaws など）を見分ける。分からなければ None。"""
    stem = Path(name).stem
    if any(w in stem for w in MEETING_WORDS):
        return None
    for kind, words in NAME_RULES:
        if any(w in stem for w in words):
            return kind
    return None


def kind_label(kind: str) -> str:
    return {**REFERENCE_KINDS, "estimate": "修繕見積書"}[kind]


def _moved_note(kind: str) -> str:
    return f"議事録ではないため「{kind_label(kind)}」として登録しました（「質問する」で確認できます）"


def _text_of(suffix: str, ai_data: bytes) -> str:
    """Word・Excel・テキストなら取り出した文字を本文にする。PDF・画像は空にし、使うときに元のファイルを AI に渡す。"""
    return ai_data.decode("utf-8") if suffix in TEXT_SUFFIXES else ""


def _join(*notes: str) -> str:
    return "。".join(n for n in notes if n)


def _find_any(digest: str) -> dict | None:
    """議事録・規約・見積書などのどれかとして、同じファイルを取り込み済みか。"""
    for kind in ("minutes", *OTHER_KINDS):
        if doc := store.find_by_hash(digest, kind):
            return doc
    return None


def _register_other(kind: str, data: bytes, name: str, title: str, digest: str, suffix: str, ai_data: bytes) -> dict:
    """議事録ではないと分かった文書を、その種類で登録する。見積書は金額・内訳を AI で読み取る。"""
    if kind == "estimate":
        doc, _ = import_estimate(data, name)
        return doc
    path, media_type = _store_original(data, name, suffix, ai_data)
    doc_id = store.add_document(kind, title, full_text=_text_of(suffix, ai_data), file_name=name,
                                file_path=path, media_type=media_type, file_hash=digest)
    return store.get_document(doc_id)


def import_minutes(data: bytes, name: str) -> tuple[dict, bool, str]:
    """議事録を1件取り込む。戻り値は（文書, 新しく取り込んだか, 小さくしたなどの説明）。

    同じ内容のファイルが取り込み済みなら、AI を呼ばずに既存の文書を返す。
    規約・見積書・財政資料と分かったものは、その種類（kind）で登録して返す。
    """
    suffix = check(name, data)
    digest = file_hash(data)
    existing = _find_any(digest)
    if existing:
        return existing, False, ""

    ai_data, ai_media_type, note = to_ai_input(data, suffix)
    kind, title = kind_by_name(name), Path(name).stem
    if kind is None:
        info = ai.extract_minutes(ai_data, ai_media_type, name, store.meeting_categories())
        kind = AI_TYPES.get(info.document_type)
        title = info.title.strip() or title
    if kind:
        doc = _register_other(kind, data, name, title, digest, suffix, ai_data)
        refresh_approvals()
        return store.get_document(doc["id"]), True, _join(_moved_note(kind), note)

    path, media_type = _store_original(data, name, suffix, ai_data)
    doc_id = store.add_document(
        "minutes", info.title, meeting_name=info.meeting_name, meeting_date=info.meeting_date,
        agenda=info.agenda, decisions=info.decisions, summary=info.summary, full_text=info.full_text,
        file_name=name, file_path=path, media_type=media_type, file_hash=digest)
    count = register_approved_finance(store.get_document(doc_id), info.approved_finance)
    return store.get_document(doc_id), True, _join(note, _finance_note(count))


def _original_of(doc: dict) -> tuple[bytes, str, str]:
    """保管している元のファイル（中身, 拡張子, ファイル名）。HEIC は JPEG で保管しているので名前も合わせる。"""
    if not doc["file_path"]:
        raise ImportFileError("元のファイルがない議事録（録音から作ったものなど）は、読み取り直しや種類の変更ができません")
    suffix = Path(doc["file_path"]).suffix.lower()
    if suffix not in MEDIA_TYPES:
        raise ImportFileError(f"保管しているファイルの形式（{suffix}）には対応していません")
    try:
        data = store.read_file(doc["file_path"])
    except OSError:
        raise ImportFileError("保管している元のファイルが見つかりません")
    stem = Path(doc["file_name"]).stem if doc.get("file_name") else doc["title"]
    return data, suffix, stem + suffix


def _move(doc: dict, kind: str, title: str, data: bytes, suffix: str, name: str) -> dict:
    """議事録を、議事録以外の種類に移す。見積書は読み取って登録し直し、もとの議事録は消す。"""
    store.delete_derived(doc["id"])
    if kind == "estimate":
        new_doc, _ = import_estimate(data, name)
        store.delete_document(doc["id"])
        return new_doc
    # 文字のファイルなら取り出した文字（＝今の本文）を残す。PDF・画像の書き起こしは使わず、元のファイルを使う
    full_text = doc["full_text"] if suffix in TEXT_SUFFIXES else ""
    store.move_to_reference(doc["id"], kind, title=title, full_text=full_text)
    refresh_approvals()
    return store.get_document(doc["id"])


def reread_minutes(doc_id: int) -> tuple[dict, str]:
    """保管している元のファイルを AI にもう一度読ませ、議事録の内容を書き換える。戻り値は（文書, 説明）。

    デモモードで取り込んだものを API キー設定後に読み直すときや、読み取り結果がおかしいときに使う。
    議事録ではなかった（規約・見積書など）と分かれば、その種類に移す。
    """
    doc = store.get_document(doc_id)
    if not doc or doc["kind"] != "minutes":
        raise ImportFileError("議事録が見つかりません")
    data, suffix, name = _original_of(doc)
    ai_data, ai_media_type, note = to_ai_input(data, suffix)
    info = ai.extract_minutes(ai_data, ai_media_type, name, store.meeting_categories(), task="reread")
    if kind := AI_TYPES.get(info.document_type):
        return _move(doc, kind, info.title.strip() or Path(name).stem, data, suffix, name), _join(_moved_note(kind), note)
    store.update_minutes_info(doc_id, title=info.title, meeting_name=info.meeting_name,
                              meeting_date=info.meeting_date, agenda=info.agenda, decisions=info.decisions,
                              summary=info.summary, full_text=info.full_text)
    count = register_approved_finance(store.get_document(doc_id), info.approved_finance)
    return store.get_document(doc_id), _join(note, _finance_note(count))


def move_minutes(doc_id: int, kind: str) -> dict:
    """議事録として取り込まれた規約・見積書・財政資料を、手でその種類に移す。

    規約・財政資料は AI を使わない。見積書は金額・内訳を AI で読み取る。
    """
    if kind not in OTHER_KINDS:
        raise ImportFileError("移す先の種類が正しくありません")
    doc = store.get_document(doc_id)
    if not doc or doc["kind"] != "minutes":
        raise ImportFileError("議事録が見つかりません")
    data, suffix, name = _original_of(doc)
    return _move(doc, kind, Path(name).stem, data, suffix, name)


# ---------------------------------------------------------------- 総会で承認された予算・決算

def _period_of(text: str) -> tuple[int | None, int | None]:
    """資料名から（第何期, 会計年度の始まりの年）を読む。例: 第20期決算書 → (20, None)、令和7年度予算書 → (None, 2025)。"""
    term = re.search(r"第\s*(\d+)\s*期", text)
    year = None
    if m := re.search(r"(令和|平成)\s*(\d+|元)\s*年度", text):
        n = 1 if m.group(2) == "元" else int(m.group(2))
        year = (2018 if m.group(1) == "令和" else 1988) + n
    elif m := re.search(r"(20\d\d)\s*年度", text):
        year = int(m.group(1))
    return (int(term.group(1)) if term else None), year


def _same_period(a: dict, term: int | None, year: int | None) -> bool:
    """承認の記録 a と、資料の（期, 年度）が同じ期を指しているか。期が両方にあれば期で、なければ年度で比べる。"""
    if term is not None and a.get("term_number") is not None:
        return term == a["term_number"]
    return year is not None and a.get("fiscal_year") is not None and year == a["fiscal_year"]


def refresh_approvals() -> None:
    """取り込んだ決算書・予算書に、同じ期の「総会で承認済み」を書き添える（details の approved_by）。

    総会の議事録や財政資料を追加・削除・読み直ししたあとに呼ぶ。AI は使わない。
    """
    docs = store.list_documents("finance")
    approvals = [d["details"]["approval"] for d in docs if d["details"].get("source_minutes_id")]
    for d in docs:
        if d["details"].get("source_minutes_id"):
            continue
        name = f'{d["title"]} {d.get("file_name") or ""}'
        kind = "決算" if "決算" in name else "予算" if "予算" in name else None
        term, year = _period_of(name)
        approved_by = [{"meeting_title": a["meeting_title"], "meeting_date": a["meeting_date"], "label": a["label"]}
                       for a in approvals if kind == a["kind"] and _same_period(a, term, year)]
        if d["details"].get("approved_by", []) != approved_by:
            store.set_details(d["id"], {**d["details"], "approved_by": approved_by})


def register_approved_finance(minutes: dict, items: list) -> int:
    """総会の議事録のうち、承認された予算・決算の部分を財政資料としても登録する。戻り値は登録した件数。

    議事録はそのまま残す。同じ議事録から前に登録したものは作り直す。
    """
    store.delete_derived(minutes["id"])
    count = 0
    if minutes["meeting_name"] == "総会":
        for item in items:
            if item.result != "承認":
                continue
            period = (f"第{item.term_number}期 " if item.term_number
                      else f"{item.fiscal_year}年度 " if item.fiscal_year else "")
            held = minutes["meeting_date"] or "日付不明"
            title = f'{period}{item.kind}（{held} {minutes["title"]}で承認）'
            text = f'{title}\n出典：{minutes["title"]}（{held}）の議事録「{item.label}」\n\n{item.text}'
            store.add_document("finance", title, meeting_date=minutes["meeting_date"], summary=item.label, full_text=text,
                               details={"source_minutes_id": minutes["id"], "approval": {
                                   "kind": item.kind, "term_number": item.term_number, "fiscal_year": item.fiscal_year,
                                   "label": item.label, "meeting_title": minutes["title"], "meeting_date": held}})
            count += 1
    refresh_approvals()
    return count


def _finance_note(count: int) -> str:
    return f"総会で承認された予算・決算 {count} 件を、財政資料にも登録しました" if count else ""


def register_finance_from_minutes(doc_id: int) -> int:
    """取り込み済みの総会の議事録から、承認された予算・決算を財政資料に登録する（AI で議事録を読み直す）。"""
    doc = store.get_document(doc_id)
    if not doc or doc["kind"] != "minutes":
        raise ImportFileError("議事録が見つかりません")
    if doc["meeting_name"] != "総会":
        raise ImportFileError("予算・決算を登録できるのは、総会の議事録だけです")
    data, media_type = ai_input_of(doc)  # 書き起こし済みなら、その文字を渡す（画像・PDF より安い）
    name = doc.get("file_name") or f'{doc["title"]}.txt'
    info = ai.extract_minutes(data, media_type, name, store.meeting_categories())
    return register_approved_finance(doc, info.approved_finance)


# ---------------------------------------------------------------- 複数の写真を1つの議事録にまとめる

MAX_PAGES = 100  # 1つの議事録にまとめられる写真の枚数


def is_image(name: str) -> bool:
    return MEDIA_TYPES.get(Path(name).suffix.lower(), "").startswith("image/")


def natural_key(name: str) -> list:
    """ファイル名を、数字の大小どおりに並べるためのキー（IMG_9 → IMG_10 の順）。"""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def pages_hash(datas: list[bytes]) -> str:
    """写真の組（順番を含む）のハッシュ値。同じ写真を同じ順番で取り込んだかの判定に使う。"""
    return file_hash("".join(file_hash(d) for d in datas).encode())


def import_minutes_pages(pages: list[tuple[bytes, str]]) -> tuple[dict, bool, str]:
    """複数の写真（ページ順）を、1つの議事録として取り込む。

    写真の向きと大きさを整えてから1つの PDF にまとめ、その PDF を保管して AI にも渡す。
    戻り値は import_minutes と同じ（議事録, 新しく取り込んだか, 説明）。
    """
    if not pages:
        raise ImportFileError("写真が選ばれていません")
    if len(pages) > MAX_PAGES:
        raise ImportFileError(f"写真が多すぎます（{len(pages)} 枚）。{MAX_PAGES} 枚までにしてください")
    for data, name in pages:
        check(name, data)
        if not is_image(name):
            raise ImportFileError(f"写真以外のファイルが含まれています: {name}")

    # 同じ写真を同じ順番で取り込んだことがあれば、二重に取り込まない
    digest = pages_hash([data for data, _ in pages])
    existing = _find_any(digest)
    if existing:
        return existing, False, ""

    pdf = pymupdf.open()
    for i, (data, name) in enumerate(pages, start=1):
        try:
            jpeg, _, _ = compress.prepare_image(data)
        except compress.CompressError as e:
            raise ImportFileError(f"{i} ページ目（{name}）: {e}")
        image = pymupdf.open(stream=jpeg, filetype="jpeg")
        rect = image[0].rect
        image.close()
        page = pdf.new_page(width=rect.width, height=rect.height)
        page.insert_image(page.rect, stream=jpeg)
    combined = pdf.tobytes(garbage=3, deflate=True)
    pdf.close()

    try:
        ai_pdf, shrink_note = compress.shrink_pdf(combined)
    except compress.CompressError as e:
        raise ImportFileError(str(e))
    first = Path(pages[0][1]).stem
    name = f"{first}ほか{len(pages) - 1}枚.pdf" if len(pages) > 1 else f"{first}.pdf"
    info = ai.extract_minutes(ai_pdf, "application/pdf", name, store.meeting_categories())
    if kind := AI_TYPES.get(info.document_type):
        doc = _register_other(kind, combined, name, info.title.strip() or Path(name).stem, digest, ".pdf", b"")
        note = f"写真 {len(pages)} 枚を1つの PDF にまとめ、{_moved_note(kind)}"
        refresh_approvals()
        return store.get_document(doc["id"]), True, _join(note, shrink_note)
    doc_id = store.add_document(
        "minutes", info.title, meeting_name=info.meeting_name, meeting_date=info.meeting_date,
        agenda=info.agenda, decisions=info.decisions, summary=info.summary, full_text=info.full_text,
        file_name=name, file_path=store.save_file(combined, name), media_type="application/pdf", file_hash=digest)
    note = f"写真 {len(pages)} 枚を1つの議事録（{len(pages)} ページの PDF）にまとめました"
    count = register_approved_finance(store.get_document(doc_id), info.approved_finance)
    return store.get_document(doc_id), True, _join(note, shrink_note, _finance_note(count))


# ---------------------------------------------------------------- 質問の根拠にする資料（規約・標準管理規約・財政資料）

REFERENCE_KINDS = {"bylaws": "管理規約・細則", "standard": "標準管理規約・参考資料", "finance": "財政資料"}
TEXT_SUFFIXES = (".docx", ".xlsx", ".txt", ".md")


def _store_original(data: bytes, name: str, suffix: str, ai_data: bytes) -> tuple[str, str]:
    """元のファイルを保管する。HEIC はブラウザで表示できないので変換後の JPEG で保管する。戻り値は（保管名, 種類）。"""
    if suffix in (".heic", ".heif"):
        return store.save_file(ai_data, f"{Path(name).stem}.jpg"), "image/jpeg"
    return store.save_file(data, name), MEDIA_TYPES[suffix]


def add_reference(data: bytes, name: str, kind: str, title: str = "") -> tuple[dict, bool]:
    """資料を登録する（AI は使わない）。戻り値は（資料, 新しく登録したか）。"""
    if kind not in REFERENCE_KINDS:
        raise ImportFileError("資料の種類が正しくありません")
    suffix = check(name, data)
    digest = file_hash(data)
    existing = store.find_by_hash(digest, kind)
    if existing:
        return existing, False
    ai_data, _, _ = to_ai_input(data, suffix)  # 開けるか・文字が取り出せるかをここで確かめる
    full_text = ai_data.decode("utf-8") if suffix in TEXT_SUFFIXES else ""
    path, media_type = _store_original(data, name, suffix, ai_data)
    doc_id = store.add_document(kind, title.strip() or Path(name).stem, full_text=full_text, file_name=name,
                                file_path=path, media_type=media_type, file_hash=digest)
    if kind == "finance":
        refresh_approvals()  # 同じ期の総会の承認を書き添える
    return store.get_document(doc_id), True


def ai_input_of(doc: dict) -> tuple[bytes, str]:
    """保管している文書を、AI に渡す形（中身, 種類）にする。文字にできるものは文字で渡す。"""
    if doc.get("full_text"):
        return doc["full_text"].encode("utf-8"), "text/plain"
    suffix = Path(doc["file_path"]).suffix.lower()
    try:
        data = store.read_file(doc["file_path"])
    except OSError:
        raise ImportFileError(f"「{doc['title']}」の元のファイルが見つかりません")
    try:
        ai_data, media_type, _ = to_ai_input(data, suffix)
    except ImportFileError as e:
        raise ImportFileError(f"「{doc['title']}」: {e}")
    return ai_data, media_type


# ---------------------------------------------------------------- 修繕見積書

def import_estimate(data: bytes, name: str, project: str = "") -> tuple[dict, bool]:
    """見積書を1件取り込み、AI で金額・内訳などを読み取る。戻り値は（見積書, 新しく取り込んだか）。

    工事名（project）を指定すると、AI の読み取りより優先する（同じ工事の見積をまとめるため）。
    """
    suffix = check(name, data)
    digest = file_hash(data)
    existing = store.find_by_hash(digest, "estimate")
    if existing:
        return existing, False
    ai_data, ai_media_type, _ = to_ai_input(data, suffix)
    known = [project.strip()] if project.strip() else store.meeting_names(kind="estimate")
    info = ai.extract_estimate(ai_data, ai_media_type, name, known)
    details = info.model_dump(exclude={"vendor", "project", "estimate_date", "summary"})
    path, media_type = _store_original(data, name, suffix, ai_data)
    doc_id = store.add_document(
        "estimate", info.vendor or Path(name).stem, meeting_name=project.strip() or info.project or "（工事名なし）",
        meeting_date=info.estimate_date, summary=info.summary,
        full_text=ai_data.decode("utf-8") if suffix in TEXT_SUFFIXES else "",
        file_name=name, file_path=path, media_type=media_type, file_hash=digest, details=details)
    return store.get_document(doc_id), True
