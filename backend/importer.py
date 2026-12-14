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


# ファイル名にこれがあり、会議の言葉が無ければ規約とみなす（「規約改正の理事会議事録」は議事録のまま）
BYLAWS_WORDS = ("規約", "細則", "規程", "規則", "協定")
MEETING_WORDS = ("議事録", "理事会", "総会", "会議")
BYLAWS_NOTE = "規約のため、議事録ではなく「管理規約・細則」として登録しました（「質問する」で使います）"


def looks_like_bylaws(name: str) -> bool:
    stem = Path(name).stem
    return any(w in stem for w in BYLAWS_WORDS) and not any(w in stem for w in MEETING_WORDS)


def _text_of(suffix: str, ai_data: bytes) -> str:
    """Word・Excel・テキストなら取り出した文字を本文にする。PDF・画像は空にし、使うときに元のファイルを AI に渡す。"""
    return ai_data.decode("utf-8") if suffix in TEXT_SUFFIXES else ""


def _join(*notes: str) -> str:
    return "。".join(n for n in notes if n)


def import_minutes(data: bytes, name: str) -> tuple[dict, bool, str]:
    """議事録を1件取り込む。戻り値は（議事録, 新しく取り込んだか, 小さくしたなどの説明）。

    同じ内容のファイルが取り込み済みなら、AI を呼ばずに既存の議事録を返す。
    規約（ファイル名か AI の判定で分かったもの）は、管理規約・細則（kind が bylaws）として登録して返す。
    """
    suffix = check(name, data)
    digest = file_hash(data)
    existing = store.find_by_hash(digest) or store.find_by_hash(digest, "bylaws")
    if existing:
        return existing, False, ""

    ai_data, ai_media_type, note = to_ai_input(data, suffix)

    # HEIC はブラウザで表示できないので、保管するのも変換後の JPEG にする（重複の判定は元ファイルで行う）
    stored, stored_name, stored_type = data, name, MEDIA_TYPES[suffix]
    if suffix in (".heic", ".heif"):
        stored, stored_name, stored_type = ai_data, f"{Path(name).stem}.jpg", "image/jpeg"

    # 規約は議事録ではなく「管理規約・細則」として登録する。ファイル名で分かれば AI を呼ばない
    if looks_like_bylaws(name):
        bylaws_title = Path(name).stem
    else:
        info = ai.extract_minutes(ai_data, ai_media_type, name, store.meeting_categories())
        bylaws_title = (info.title.strip() or Path(name).stem) if info.document_type == "規約" else None
    if bylaws_title is not None:
        doc_id = store.add_document(
            "bylaws", bylaws_title, full_text=_text_of(suffix, ai_data), file_name=name,
            file_path=store.save_file(stored, stored_name), media_type=stored_type, file_hash=digest)
        return store.get_document(doc_id), True, _join(BYLAWS_NOTE, note)

    doc_id = store.add_document(
        "minutes", info.title, meeting_name=info.meeting_name, meeting_date=info.meeting_date,
        agenda=info.agenda, decisions=info.decisions, summary=info.summary, full_text=info.full_text,
        file_name=name, file_path=store.save_file(stored, stored_name), media_type=stored_type, file_hash=digest)
    return store.get_document(doc_id), True, note


def reread_minutes(doc_id: int) -> tuple[dict, str]:
    """保管している元のファイルを AI にもう一度読ませ、議事録の内容を書き換える。戻り値は（議事録, 説明）。

    デモモードで取り込んだものを API キー設定後に読み直すときや、読み取り結果がおかしいときに使う。
    """
    doc = store.get_document(doc_id)
    if not doc or doc["kind"] != "minutes":
        raise ImportFileError("議事録が見つかりません")
    if not doc["file_path"]:
        raise ImportFileError("元のファイルがないため読み取り直せません（録音から作った議事録など）")
    suffix = Path(doc["file_path"]).suffix.lower()
    if suffix not in MEDIA_TYPES:
        raise ImportFileError(f"保管しているファイルの形式（{suffix}）は読み取り直せません")
    try:
        data = store.read_file(doc["file_path"])
    except OSError:
        raise ImportFileError("保管している元のファイルが見つかりません")
    ai_data, ai_media_type, note = to_ai_input(data, suffix)
    info = ai.extract_minutes(ai_data, ai_media_type, doc["file_name"] or f"議事録{suffix}", store.meeting_categories(),
                              task="reread")
    if info.document_type == "規約":
        store.move_to_bylaws(doc_id, title=info.title.strip() or _stem_of(doc), full_text=_text_of(suffix, ai_data))
        return store.get_document(doc_id), _join(BYLAWS_NOTE, note)
    store.update_minutes_info(doc_id, title=info.title, meeting_name=info.meeting_name,
                              meeting_date=info.meeting_date, agenda=info.agenda, decisions=info.decisions,
                              summary=info.summary, full_text=info.full_text)
    return store.get_document(doc_id), note


def _stem_of(doc: dict) -> str:
    return Path(doc["file_name"]).stem if doc.get("file_name") else doc["title"]


def move_minutes_to_bylaws(doc_id: int) -> dict:
    """議事録として取り込まれた規約を、手で「管理規約・細則」に移す（AI は使わない）。"""
    doc = store.get_document(doc_id)
    if not doc or doc["kind"] != "minutes":
        raise ImportFileError("議事録が見つかりません")
    if not doc["file_path"]:
        raise ImportFileError("元のファイルがない議事録（録音から作ったものなど）は、規約に移せません")
    suffix = Path(doc["file_path"]).suffix.lower()
    # 文字のファイルなら取り出した文字（＝今の本文）を残す。PDF・画像の書き起こしは使わず、元のファイルを使う
    full_text = doc["full_text"] if suffix in TEXT_SUFFIXES else ""
    store.move_to_bylaws(doc_id, title=_stem_of(doc), full_text=full_text)
    return store.get_document(doc_id)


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
    existing = store.find_by_hash(digest) or store.find_by_hash(digest, "bylaws")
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
    if info.document_type == "規約":
        doc_id = store.add_document("bylaws", info.title.strip() or Path(name).stem, file_name=name,
                                    file_path=store.save_file(combined, name), media_type="application/pdf",
                                    file_hash=digest)
        note = f"写真 {len(pages)} 枚を1つの PDF にまとめ、{BYLAWS_NOTE}"
        return store.get_document(doc_id), True, _join(note, shrink_note)
    doc_id = store.add_document(
        "minutes", info.title, meeting_name=info.meeting_name, meeting_date=info.meeting_date,
        agenda=info.agenda, decisions=info.decisions, summary=info.summary, full_text=info.full_text,
        file_name=name, file_path=store.save_file(combined, name), media_type="application/pdf", file_hash=digest)
    note = f"写真 {len(pages)} 枚を1つの議事録（{len(pages)} ページの PDF）にまとめました"
    return store.get_document(doc_id), True, note + (f"。{shrink_note}" if shrink_note else "")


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
