"""データの保存（SQLite）と、アップロードされた元ファイルの保管。

data/app.db   … 議事録・規約・タスクの情報
data/files/   … アップロードされた元ファイル（PDF・画像・テキスト）
"""

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
FILES_DIR = DATA_DIR / "files"
DB_PATH = DATA_DIR / "app.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,          -- minutes（議事録） / draft（MeetMemo の議事録案） / bylaws（規約・細則）
                                          -- / standard（標準管理規約などの参考資料） / finance（財政資料） / estimate（見積書）
                                          -- / agenda（次回の議案書案） / budget（予算案） / handover（理事長の引継ぎ書）
    meeting_name  TEXT NOT NULL DEFAULT '',
    meeting_date  TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    agenda        TEXT NOT NULL DEFAULT '[]',   -- JSON の配列
    decisions     TEXT NOT NULL DEFAULT '[]',   -- JSON の配列
    summary       TEXT NOT NULL DEFAULT '',
    full_text     TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT 'upload', -- upload（取り込み） / meetmemo（録音から作成）
    file_name     TEXT NOT NULL DEFAULT '',
    file_path     TEXT NOT NULL DEFAULT '',
    media_type    TEXT NOT NULL DEFAULT '',
    file_hash     TEXT NOT NULL DEFAULT '',     -- 元ファイルの SHA-256（二重取り込みの防止）
    details       TEXT NOT NULL DEFAULT '{}',   -- JSON。見積書の金額・内訳など、種類ごとの項目
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id   INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    assignee      TEXT NOT NULL,
    email         TEXT NOT NULL DEFAULT '',     -- 通知先（空なら通知しない）
    description   TEXT NOT NULL,
    due_date      TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'open',  -- open（未完了） / done（完了）
    notified_at   TEXT NOT NULL DEFAULT '',
    checked_at    TEXT NOT NULL DEFAULT '',  -- 担当者に進捗を確認した日時
    progress      TEXT NOT NULL DEFAULT '',  -- 担当者から聞いた進捗のメモ
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (           -- 組合ごとの設定（会計年度・総会の段取りなど）
    key           TEXT PRIMARY KEY,
    value         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handover_notes (     -- 理事長の引継ぎ事項（日ごろ書き溜める）
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    content       TEXT NOT NULL,
    author        TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);
"""


# 会議の分類。議事録・議事録案・議案書はこのどれかに分ける（定期総会・臨時総会は「総会」にまとめる）
# 理事会・総会は全組合共通。そのほかの会議は組合ごとに「設定」で最大5つまで登録できる
FIXED_MEETINGS = ("理事会", "総会")
MAX_CUSTOM_MEETINGS = 5
OTHER_MEETING = "その他"  # どれにも当たらないもの（AI が無理に当てはめないように）


def meeting_categories() -> tuple[str, ...]:
    """この組合の会議の分類（理事会・総会と、組合が登録した会議）。「その他」は含めない。"""
    return FIXED_MEETINGS + tuple(get_settings()["custom_meetings"])


def normalize_meeting_name(name: str, categories: tuple[str, ...]) -> str:
    """以前の版で自由に付けた会議名を、決まった分類に直す。"""
    if name in categories or name == OTHER_MEETING:
        return name
    for custom in categories[len(FIXED_MEETINGS):]:
        if custom in name:
            return custom
    if "総会" in name:
        return "総会"
    if "理事会" in name:
        return "理事会"
    return OTHER_MEETING


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init() -> None:
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        # 以前の版で作ったデータベースには file_hash の列が無いので足す
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(documents)")}
        if "file_hash" not in columns:
            conn.execute("ALTER TABLE documents ADD COLUMN file_hash TEXT NOT NULL DEFAULT ''")
        if "details" not in columns:
            conn.execute("ALTER TABLE documents ADD COLUMN details TEXT NOT NULL DEFAULT '{}'")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(file_hash)")
        # 会議名を決まった分類にそろえる（以前の版のデータのため）
        saved = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
        categories = FIXED_MEETINGS + tuple(json.loads(saved.get("custom_meetings", "[]")))
        for row in conn.execute("SELECT id, meeting_name FROM documents WHERE kind IN ('minutes', 'draft', 'agenda')").fetchall():
            fixed = normalize_meeting_name(row["meeting_name"], categories)
            if fixed != row["meeting_name"]:
                conn.execute("UPDATE documents SET meeting_name = ? WHERE id = ?", (fixed, row["id"]))
        task_columns = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
        for column in ("checked_at", "progress"):
            if column not in task_columns:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        # MeetMemo で作ったものは議事録ではなく議事録案（下書き）。以前の版で議事録として保存したものを移す
        conn.execute("UPDATE documents SET kind = 'draft' WHERE kind = 'minutes' AND source = 'meetmemo'")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def save_file(data: bytes, original_name: str) -> str:
    """元ファイルを、推測されにくい名前で保存する（元の名前は DB に残す）。"""
    suffix = Path(original_name).suffix.lower()[:10]
    path = FILES_DIR / f"{uuid.uuid4().hex}{suffix}"
    path.write_bytes(data)
    return path.name


def read_file(stored_name: str) -> bytes:
    return (FILES_DIR / Path(stored_name).name).read_bytes()


def _row(row: sqlite3.Row) -> dict:
    d = dict(row)
    for key in ("agenda", "decisions", "details"):
        if key in d:
            d[key] = json.loads(d[key])
    return d


# ---------------------------------------------------------------- 文書（議事録・議事録案・規約・財政資料・見積書）

def add_document(kind: str, title: str, *, meeting_name="", meeting_date="", agenda=(), decisions=(),
                 summary="", full_text="", source="upload", file_name="", file_path="", media_type="",
                 file_hash="", details=None) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO documents (kind, meeting_name, meeting_date, title, agenda, decisions, summary,
                                      full_text, source, file_name, file_path, media_type, file_hash, details,
                                      created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (kind, meeting_name, meeting_date, title, json.dumps(list(agenda), ensure_ascii=False),
             json.dumps(list(decisions), ensure_ascii=False), summary, full_text, source,
             file_name, file_path, media_type, file_hash, json.dumps(details or {}, ensure_ascii=False), now()))
        return cur.lastrowid


def update_minutes_info(doc_id: int, *, title: str, meeting_name: str, meeting_date: str, agenda, decisions,
                        summary: str, full_text: str) -> None:
    """AI が読み取った内容（会議名・開催日・議題など）を書き換える。元のファイルやタスクはそのまま。"""
    with connect() as conn:
        conn.execute(
            """UPDATE documents SET title = ?, meeting_name = ?, meeting_date = ?, agenda = ?, decisions = ?,
                                    summary = ?, full_text = ? WHERE id = ?""",
            (title, meeting_name, meeting_date, json.dumps(list(agenda), ensure_ascii=False),
             json.dumps(list(decisions), ensure_ascii=False), summary, full_text, doc_id))


def move_to_reference(doc_id: int, kind: str, *, title: str, full_text: str) -> None:
    """議事録として取り込んでしまった規約・財政資料などを、その種類（kind）に移す。元のファイルはそのまま。"""
    with connect() as conn:
        conn.execute(
            """UPDATE documents SET kind = ?, title = ?, meeting_name = '', meeting_date = '',
                                    agenda = '[]', decisions = '[]', summary = '', full_text = ? WHERE id = ?""",
            (kind, title, full_text, doc_id))


def update_minutes_index(doc_id: int, *, meeting_name: str | None = None, meeting_date: str | None = None,
                         title: str | None = None) -> None:
    """会議名・開催日・表題を手で直す。"""
    fields = {k: v for k, v in (("meeting_name", meeting_name), ("meeting_date", meeting_date), ("title", title))
              if v is not None}
    if not fields:
        return
    with connect() as conn:
        conn.execute(f"UPDATE documents SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                     (*fields.values(), doc_id))


def list_documents(kind: str) -> list[dict]:
    """会議名ごと・開催日の新しい順に並べる（本文は重いので含めない）。"""
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, kind, meeting_name, meeting_date, title, agenda, decisions, summary, source,
                      file_name, file_path, media_type, details, created_at
               FROM documents WHERE kind = ?
               ORDER BY meeting_name, meeting_date DESC, id DESC""", (kind,)).fetchall()
    return [_row(r) for r in rows]


def all_minutes() -> list[dict]:
    """議事録を本文つきで全部読む（質問に関係する議事録を選ぶため）。"""
    with connect() as conn:
        rows = conn.execute("SELECT * FROM documents WHERE kind = 'minutes' AND full_text != ''").fetchall()
    return [_row(r) for r in rows]


def get_document(doc_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    return _row(row) if row else None


def find_by_hash(digest: str, kind: str = "minutes") -> dict | None:
    """同じ内容のファイルから取り込んだ文書を探す。"""
    with connect() as conn:
        row = conn.execute("SELECT id FROM documents WHERE kind = ? AND file_hash = ?", (kind, digest)).fetchone()
    return get_document(row["id"]) if row else None


def search_minutes(keyword: str = "", meeting_name: str = "", date_from: str = "", date_to: str = "",
                   limit: int = 100) -> list[dict]:
    """議事録をキーワード・会議名・開催日の範囲で探す（AI は使わない）。新しい順。

    キーワードは空白区切りで、すべてを含むものを探す。該当箇所の前後を snippet として返す。
    """
    words = keyword.split()
    sql = "SELECT * FROM documents WHERE kind = 'minutes'"
    args: list = []
    for w in words:
        sql += " AND (title || ' ' || meeting_name || ' ' || agenda || ' ' || decisions || ' ' || summary || ' ' || full_text) LIKE ?"
        args.append(f"%{w}%")
    if meeting_name:
        sql += " AND meeting_name = ?"
        args.append(meeting_name)
    if date_from:
        sql += " AND meeting_date >= ?"
        args.append(date_from)
    if date_to:
        sql += " AND meeting_date != '' AND meeting_date <= ?"
        args.append(date_to)
    sql += " ORDER BY meeting_date DESC, id DESC LIMIT ?"
    args.append(limit)
    with connect() as conn:
        rows = [_row(r) for r in conn.execute(sql, args).fetchall()]
    results = []
    for d in rows:
        text = d.pop("full_text") or d["summary"]
        snippet = ""
        if words:
            pos = text.find(words[0])
            if pos >= 0:
                start = max(0, pos - 60)
                snippet = ("…" if start else "") + text[start:pos + 100].replace("\n", " ") + "…"
        results.append({**d, "snippet": snippet})
    return results


def delete_document(doc_id: int) -> bool:
    """文書を削除する。総会の議事録なら、そこから登録した予算・決算（財政資料）も消す。"""
    doc = get_document(doc_id)
    if doc is None:
        return False
    delete_derived(doc_id)
    with connect() as conn:
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    if doc["file_path"]:
        (FILES_DIR / doc["file_path"]).unlink(missing_ok=True)
    return True


def delete_derived(minutes_id: int) -> int:
    """総会の議事録から登録した予算・決算（財政資料）を消す。戻り値は消した件数。元のファイルは持たない。"""
    with connect() as conn:
        cur = conn.execute("DELETE FROM documents WHERE kind = 'finance' AND json_extract(details, '$.source_minutes_id') = ?",
                           (minutes_id,))
        return cur.rowcount


def set_details(doc_id: int, details: dict) -> None:
    """種類ごとの項目（details）を書き換える。"""
    with connect() as conn:
        conn.execute("UPDATE documents SET details = ? WHERE id = ?", (json.dumps(details, ensure_ascii=False), doc_id))


def meeting_names(exclude_id: int | None = None, kind: str = "minutes") -> list[str]:
    """登録済みの会議名（見積書では工事名）。exclude_id を渡すと、その文書だけが使っている名前は含めない。"""
    with connect() as conn:
        rows = conn.execute("SELECT DISTINCT meeting_name FROM documents WHERE kind = ? AND meeting_name != ''"
                            " AND id != ?", (kind, exclude_id or 0))
        return [r[0] for r in rows]


# ---------------------------------------------------------------- タスク

def add_task(document_id: int, assignee: str, description: str, due_date: str, email: str = "") -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO tasks (document_id, assignee, email, description, due_date, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (document_id, assignee, email, description, due_date, now()))
        return cur.lastrowid


def list_tasks() -> list[dict]:
    """未完了を先に、期限の近い順に並べる（期限なしは後ろ）。"""
    with connect() as conn:
        rows = conn.execute(
            """SELECT t.*, d.title AS meeting_title, d.meeting_date, d.kind AS document_kind
               FROM tasks t JOIN documents d ON d.id = t.document_id
               ORDER BY t.status = 'done', t.due_date = '', t.due_date, t.id""").fetchall()
    return [dict(r) for r in rows]


def get_task(task_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            """SELECT t.*, d.title AS meeting_title, d.meeting_date, d.kind AS document_kind
               FROM tasks t JOIN documents d ON d.id = t.document_id WHERE t.id = ?""", (task_id,)).fetchone()
    return dict(row) if row else None


def update_task(task_id: int, **fields) -> None:
    allowed = {k: v for k, v in fields.items() if k in ("status", "notified_at", "assignee", "email", "due_date", "checked_at", "progress")}
    if not allowed:
        return
    sets = ", ".join(f"{k} = ?" for k in allowed)
    with connect() as conn:
        conn.execute(f"UPDATE tasks SET {sets} WHERE id = ?", (*allowed.values(), task_id))


# ---------------------------------------------------------------- 理事長の引継ぎ事項

def add_note(content: str, author: str = "") -> int:
    with connect() as conn:
        return conn.execute("INSERT INTO handover_notes (content, author, created_at) VALUES (?, ?, ?)",
                            (content, author, now())).lastrowid


def list_notes() -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM handover_notes ORDER BY id DESC")]


def delete_note(note_id: int) -> bool:
    with connect() as conn:
        return conn.execute("DELETE FROM handover_notes WHERE id = ?", (note_id,)).rowcount > 0


# ---------------------------------------------------------------- 組合ごとの設定

# 既定値。画面の「設定」で組合ごとに変えられる
DEFAULT_SETTINGS = {
    "fiscal_start_month": 4,   # 会計年度の始まりの月（4 なら 4月〜翌3月）
    "gm_prepare_weeks": 8,     # 総会：予算案・議案書を作る（開催日の何週間前）
    "gm_approve_weeks": 5,     # 総会：理事会で承認
    "gm_audit_weeks": 4,       # 総会：監事の監査
    "gm_distribute_weeks": 3,  # 総会：招集通知・議案書の配布（規約では2週間前でも、郵便事情を見込んで早めに）
    "board_distribute_weeks": 2,  # 理事会・その他の会議：議案書の配布
    "custom_meetings": [],     # 理事会・総会のほかの会議名（最大5つ）
    "standard_type": "single",  # 根拠にする標準管理規約の型（single 単棟型／complex 団地型／mixed 複合用途型）
}


def get_settings() -> dict:
    with connect() as conn:
        saved = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM settings")}
    result = {}
    for k, default in DEFAULT_SETTINGS.items():
        if k not in saved:
            result[k] = default
        else:
            result[k] = (json.loads(saved[k]) if isinstance(default, list)
                         else saved[k] if isinstance(default, str) else int(saved[k]))
    return result


def save_settings(values: dict) -> dict:
    with connect() as conn:
        for k, v in values.items():
            if k in DEFAULT_SETTINGS:
                default = DEFAULT_SETTINGS[k]
                value = (json.dumps(v, ensure_ascii=False) if isinstance(default, list)
                         else str(v) if isinstance(default, str) else str(int(v)))
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, value))
    return get_settings()


def count_by_meeting(name: str) -> int:
    """その会議名を使っている議事録・議事録案・議案書の数。"""
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM documents WHERE kind IN ('minutes', 'draft', 'agenda') "
                            "AND meeting_name = ?", (name,)).fetchone()[0]
