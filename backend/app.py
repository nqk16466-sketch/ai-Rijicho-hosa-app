"""AI理事長（MeetMemo）の API サーバー。

起動: .venv\\Scripts\\python.exe -m uvicorn backend.app:app --port 8000
frontend/dist（npm run build で作る画面）があれば、画面もこのサーバーから配信する（公開用）。
"""

import base64
import asyncio
import binascii
import hashlib
import hmac
import html
import logging
import os
import secrets
import smtplib
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from . import ai, compress, importer, laws, outputs, retrieval, standard_rules, store  # noqa: E402  .env を読んでから読み込む

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("ai-rijicho-hosa")


# 受け付ける大きさの上限（元ファイルの上限＋フォームの余白）。AI に送る分は compress.py で小さくする
app = FastAPI(title="AI理事長 API", max_body_size=importer.MAX_FILE_BYTES + 1024 * 1024)
app.add_middleware(
    CORSMiddleware,
    # 画面を置く場所（開発中の Vite と、将来の GitHub Pages）だけから呼べるようにする
    allow_origins=[o.strip() for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:5173").split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)
# 画面のプログラム（約270KB）などを圧縮して送る（約3分の1になり、iPhone で開くのが速くなる）
app.add_middleware(GZipMiddleware, minimum_size=1000)
store.init()


@app.middleware("http")
async def cache_headers(request: Request, call_next):
    """画面のファイルを端末に残し、2回目からは送り直さないようにする。"""
    res = await call_next(request)
    path = request.url.path
    if res.status_code == 200 and "cache-control" not in res.headers:
        if path.startswith("/assets/"):
            # ビルドのたびに名前が変わるファイル（index-xxxx.js）なので、長く残してよい
            res.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        elif path.endswith(".png"):
            res.headers["Cache-Control"] = "private, max-age=86400"
        elif not path.startswith("/api/"):
            # 入口のページ（index.html）は、新しい版にすぐ入れ替わるよう毎回確かめる
            res.headers["Cache-Control"] = "no-cache"
    return res


# ---------------------------------------------------------------- 合言葉（公開版）

# 公開版では、ID と合言葉（APP_USER / APP_PASSWORD）を知っている人だけが開けるようにする。
# 合言葉は Render の画面（Environment）だけに設定し、コードや GitHub には書かない。
# 公開版（PUBLIC_DEMO=1）で合言葉が未設定なら、だれも開けないようにする（設定し忘れて誰でも開ける状態にしないため）。
# 自分のパソコン（127.0.0.1）で使うときは、合言葉を設定しなければ今までどおり開ける。
#
# 入り方は2つ：
# - ログイン画面（/login）で ID と合言葉を入れると、ログインの印（Cookie）を30日間残す。
#   iPhone のホーム画面から開いたアプリでは、ブラウザの ID・合言葉の窓（ベーシック認証）が出ないため、この画面を使う。
# - HTTP ベーシック認証のヘッダー（curl -u など）。今までどおり受け付ける。
# Render の死活確認（合言葉を送れない。モードとモデル名しか返さない）と、アイコンの画像は合言葉なしで返す。
# iPhone はホーム画面のアイコンを合言葉なしで取りに来ることがあるため。
OPEN_PATHS = {"/api/status", "/favicon.png", "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png"}
LOGIN_PATH = "/login"
COOKIE_NAME = "rijicho_login"
COOKIE_DAYS = 30


def _authorized(header: str, user: str, password: str) -> bool:
    if not header.startswith("Basic "):
        return False
    try:
        given_user, _, given_password = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return False
    return _same(given_user, user) & _same(given_password, password)


def _same(a: str, b: str) -> bool:
    # 比べる時間で中身を推測されないよう、compare_digest で比べる
    return secrets.compare_digest(a.encode(), b.encode())


def _sign(user: str, password: str, expires: int) -> str:
    # 合言葉を鍵にした署名。合言葉を変えると、それまでのログインの印は使えなくなる
    return hmac.new(password.encode(), f"{user}:{expires}".encode(), hashlib.sha256).hexdigest()


def _make_cookie(user: str, password: str) -> str:
    expires = int(time.time()) + COOKIE_DAYS * 86400
    return f"{expires}.{_sign(user, password, expires)}"


def _cookie_ok(value: str, user: str, password: str) -> bool:
    expires, _, sig = value.partition(".")
    if not expires.isdigit() or int(expires) < time.time():
        return False
    return _same(sig, _sign(user, password, int(expires)))


def _safe_next(path: str) -> str:
    # ログイン後に戻る先は、このサイトの中だけにする（ほかのサイトへ飛ばされないように）
    return path if path.startswith("/") and not path.startswith("//") and not path.startswith(LOGIN_PATH) else "/"


def _login_page(next_path: str, error: str = "", status: int = 401) -> HTMLResponse:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    body = f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AI理事長</title>
<link rel="icon" type="image/png" sizes="48x48" href="/favicon.png">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<meta name="apple-mobile-web-app-title" content="AI理事長">
<meta name="theme-color" content="#1f5fa8">
<style>
body{{margin:0;font-family:system-ui,-apple-system,"Hiragino Sans","Yu Gothic UI",sans-serif;background:#eef3f9;color:#1d2733}}
main{{box-sizing:border-box;width:calc(100% - 32px);max-width:400px;margin:12vh auto 0;padding:28px 24px;background:#fff;border-radius:16px;box-shadow:0 4px 18px rgba(0,0,0,.08)}}
h1{{display:flex;align-items:center;gap:10px;font-size:22px;margin:0 0 20px}}
h1 img{{width:44px;height:44px;border-radius:10px}}
label{{display:block;font-size:15px;margin:14px 0 6px}}
input{{box-sizing:border-box;width:100%;font-size:17px;padding:12px;border:1px solid #b9c6d6;border-radius:10px}}
button{{width:100%;margin-top:22px;padding:14px;font-size:17px;font-weight:bold;color:#fff;background:#1f5fa8;border:0;border-radius:10px}}
.err{{color:#b3261e;font-size:15px;margin:0 0 8px}}
</style></head>
<body><main>
<h1><img src="/icon-192.png" alt="">AI理事長</h1>
{err}
<form method="post" action="{LOGIN_PATH}">
<input type="hidden" name="next" value="{html.escape(next_path)}">
<label for="u">ID</label>
<input id="u" name="username" autocomplete="username" autocapitalize="none" autocorrect="off" required>
<label for="p">パスワード</label>
<input id="p" name="password" type="password" autocomplete="current-password" required>
<button type="submit">ログイン</button>
</form>
</main></body></html>"""
    return HTMLResponse(body, status_code=status,
                        headers={"Cache-Control": "no-store"})


@app.middleware("http")
async def require_password(request: Request, call_next):
    password = os.getenv("APP_PASSWORD", "")
    user = os.getenv("APP_USER", "demo")
    path = request.url.path
    if path in OPEN_PATHS or (not password and os.getenv("PUBLIC_DEMO") != "1"):
        return await call_next(request)
    if not password:
        return PlainTextResponse("パスワード（APP_PASSWORD）が設定されていないため、開けません。Render の Environment で設定してください。",
                                 status_code=503)

    if path == LOGIN_PATH:
        if request.method != "POST":
            return _login_page(_safe_next(request.query_params.get("next", "/")), status=200)
        form = await request.form()
        next_path = _safe_next(str(form.get("next", "/")))
        if not (_same(str(form.get("username", "")), user) & _same(str(form.get("password", "")), password)):
            await asyncio.sleep(1)  # 総当たりで試されにくくする
            return _login_page(next_path, "ID かパスワードが違います。")
        res = RedirectResponse(next_path, status_code=303)
        res.set_cookie(COOKIE_NAME, _make_cookie(user, password), max_age=COOKIE_DAYS * 86400, httponly=True,
                       secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https", samesite="lax")
        return res

    if (_cookie_ok(request.cookies.get(COOKIE_NAME, ""), user, password)
            or _authorized(request.headers.get("authorization", ""), user, password)):
        return await call_next(request)
    if path.startswith("/api/"):
        # 画面からの呼び出し。画面の側でログイン画面に移る
        return PlainTextResponse("ID とパスワードを入れてください。", status_code=401)
    # 画面を開こうとしたとき：ログイン画面を出す（ブラウザの ID・合言葉の窓は出さない）
    nxt = path + (f"?{request.url.query}" if request.url.query else "")
    return _login_page(_safe_next(nxt))


# ---------------------------------------------------------------- 共通

async def read_upload(file: UploadFile, allowed_suffixes: set[str]) -> tuple[bytes, str]:
    """アップロードを読み、形式と大きさを確かめる。戻り値は（中身, 種類）。"""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in allowed_suffixes:
        raise HTTPException(400, f"このファイル形式（{suffix or '拡張子なし'}）には対応していません")
    data = await file.read()
    try:
        importer.check(file.filename, data)
    except importer.ImportFileError as e:
        raise HTTPException(400, str(e))
    return data, importer.MEDIA_TYPES[suffix]


def call_ai(func, *args):
    """AI の呼び出しで起きるエラーを、画面に出せる日本語のメッセージにする。"""
    import anthropic  # 起動を速くするため、ここで読み込む（2回目からは読み込み済みのものを使う）
    try:
        return func(*args)
    except importer.ImportFileError as e:
        raise HTTPException(400, str(e))
    except ai.AIRefusedError as e:
        raise HTTPException(422, str(e))
    except anthropic.AuthenticationError:
        raise HTTPException(502, "Claude API の認証に失敗しました。API キーを確認してください")
    except anthropic.RateLimitError:
        raise HTTPException(503, "AI の利用が混み合っています。少し待ってからやり直してください")
    except anthropic.BadRequestError as e:
        logger.warning("AI へのリクエストが不正: %s", e.message)
        raise HTTPException(400, f"AI が内容を処理できませんでした: {e.message}")
    except anthropic.APIStatusError as e:
        logger.error("AI のエラー（%s）: %s", e.status_code, e.message)
        raise HTTPException(502, "AI でエラーが起きました。時間をおいてやり直してください")
    except anthropic.APIConnectionError:
        raise HTTPException(502, "AI に接続できませんでした。ネットワークを確認してください")


@app.get("/api/status")
def status():
    return {"mode": "demo" if ai.is_demo_mode() else "live", "models": {t: ai.model_for(t) for t in ai.TASK_MODELS},
            "mail": outputs.mail_configured(),
            # インターネットに公開したデモ（PUBLIC_DEMO=1）。画面に「個人情報を入れない」注意を出す
            "public_demo": os.getenv("PUBLIC_DEMO") == "1"}


# ---------------------------------------------------------------- 課題2：議事録アーカイブ

@app.get("/api/minutes")
def list_minutes():
    return store.list_documents("minutes")


@app.get("/api/minutes/{doc_id}")
def get_minutes(doc_id: int):
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] != "minutes":
        raise HTTPException(404, "議事録が見つかりません")
    return doc


@app.post("/api/minutes/import")
async def import_minutes(file: UploadFile = File(...)):
    data = await file.read()
    doc, created, note = call_ai(importer.import_minutes, data, file.filename or "")
    if created:
        logger.info("%sを取り込みました: %s（%s）%s",
                    "議事録" if doc["kind"] == "minutes" else importer.kind_label(doc["kind"]),
                    doc["title"], doc["meeting_date"], note)
    return {**doc, "duplicate": not created, "note": note}


@app.post("/api/minutes/import-pages")
async def import_minutes_pages(files: list[UploadFile] = File(...)):
    """複数の写真を、送られた順番をページ順として1つの議事録にする。"""
    pages = [(await f.read(), f.filename or "") for f in files]
    doc, created, note = call_ai(importer.import_minutes_pages, pages)
    if created:
        logger.info("写真 %d 枚を1つの議事録として取り込みました: %s", len(pages), doc["title"])
    return {**doc, "duplicate": not created, "note": note}


@app.post("/api/minutes/{doc_id}/reread")
def reread_minutes(doc_id: int):
    """保管している元のファイルを AI にもう一度読ませ、会議名・開催日・要約などを書き換える。"""
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] != "minutes":
        raise HTTPException(404, "見つかりません")
    doc, note = call_ai(importer.reread_minutes, doc_id)
    logger.info("議事録を読み取り直しました: %d %s", doc_id, doc["title"])
    return {**doc, "note": note}


class MoveRequest(BaseModel):
    kind: str  # bylaws（規約）/ standard（標準管理規約）/ finance（財政資料）/ estimate（見積書）


@app.post("/api/minutes/{doc_id}/move")
def move_minutes(doc_id: int, req: MoveRequest):
    """議事録として取り込まれた規約・見積書・財政資料を、その種類に移す（見積書は AI で読み取る）。"""
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] != "minutes":
        raise HTTPException(404, "見つかりません")
    moved = call_ai(importer.move_minutes, doc_id, req.kind)
    logger.info("議事録を%sに移しました: %d → %d %s", importer.kind_label(req.kind), doc_id, moved["id"], moved["title"])
    return moved


@app.post("/api/minutes/{doc_id}/finance")
def register_finance(doc_id: int):
    """取り込み済みの総会の議事録から、承認された予算・決算を財政資料に登録する（AI で読み直す）。"""
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] != "minutes":
        raise HTTPException(404, "見つかりません")
    count = call_ai(importer.register_finance_from_minutes, doc_id)
    logger.info("総会の議事録から予算・決算を財政資料に登録しました: %d（%d 件）", doc_id, count)
    return {"count": count}


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int):
    if not store.delete_document(doc_id):
        raise HTTPException(404, "見つかりません")
    importer.refresh_approvals()  # 総会の議事録や決算書を消したら「承認済み」の書き添えも直す
    return {"ok": True}


@app.get("/api/documents/{doc_id}/file")
def download_file(doc_id: int):
    doc = store.get_document(doc_id)
    if doc is None or not doc["file_path"]:
        raise HTTPException(404, "元ファイルがありません")
    return Response(store.read_file(doc["file_path"]), media_type=doc["media_type"],
                    headers={"Content-Disposition": "inline"})


# ---------------------------------------------------------------- 課題1：質問する（検索・決議の確認・見積比較・相談）

ACCEPT = set(importer.MEDIA_TYPES)
# Claude に一度に送れるのは 32MB まで（画像・PDF は base64 で約 1.33 倍になる）
MAX_REQUEST_BYTES = 30 * 1024 * 1024


@app.get("/api/references")
def list_references():
    """質問の根拠にする資料。種類ごと。"""
    return {kind: store.list_documents(kind) for kind in importer.REFERENCE_KINDS}


@app.post("/api/references")
async def add_reference(file: UploadFile = File(...), kind: str = Form(...), title: str = Form("")):
    data, _ = await read_upload(file, ACCEPT)
    try:
        doc, created = importer.add_reference(data, file.filename, kind, title)
    except importer.ImportFileError as e:
        raise HTTPException(400, str(e))
    return {**doc, "duplicate": not created}


@app.get("/api/search/minutes")
def search_minutes(q: str = "", meeting_name: str = "", date_from: str = "", date_to: str = ""):
    """1. 議事録を検索（AI は使わない）。"""
    return store.search_minutes(q, meeting_name, date_from, date_to)


@app.get("/api/meeting-names")
def meeting_names():
    """会議の分類。「その他」は、その他に分けた議事録があるときだけ出す。"""
    names = list(store.meeting_categories())
    return names + [store.OTHER_MEETING] if store.OTHER_MEETING in store.meeting_names() else names


def _check_meeting_name(name: str, allow_other: bool = False) -> str:
    allowed = store.meeting_categories() + ((store.OTHER_MEETING,) if allow_other else ())
    if name not in allowed:
        raise HTTPException(400, f"会議名は {'・'.join(allowed)} のどれかを選んでください")
    return name


class MinutesEdit(BaseModel):
    meeting_name: str | None = None
    meeting_date: str | None = None
    title: str | None = None


@app.patch("/api/minutes/{doc_id}")
def edit_minutes(doc_id: int, upd: MinutesEdit):
    """AI の読み取りが違っていたときに、会議名・開催日・表題を手で直す。"""
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] != "minutes":
        raise HTTPException(404, "見つかりません")
    if upd.meeting_name is not None:
        _check_meeting_name(upd.meeting_name, allow_other=True)
    if upd.meeting_date:
        try:
            date.fromisoformat(upd.meeting_date)
        except ValueError:
            raise HTTPException(400, "開催日を YYYY-MM-DD の形で指定してください")
    if upd.title is not None and not upd.title.strip():
        raise HTTPException(400, "表題を入力してください")
    store.update_minutes_index(doc_id, meeting_name=upd.meeting_name, meeting_date=upd.meeting_date,
                               title=upd.title.strip() if upd.title else None)
    return store.get_document(doc_id)


def _sources(mode: str, question: str) -> tuple[list[dict], dict]:
    """相談の種類ごとに、AI に渡す資料を集める。戻り値は（資料, 議事録の選び方の説明）。

    規約・財政資料などは毎回同じなので先に並べ（stable）、キャッシュを効かせる。
    議事録は件数が増えても AI に渡す量がほぼ一定になるよう、質問に関係しそうなものだけを選ぶ（retrieval.py）。
    """
    kinds = {"decisions": [], "rules": ["bylaws", "standard"], "finance": ["finance", "bylaws"]}[mode]
    docs = []
    for kind in kinds:
        for d in sorted(store.list_documents(kind), key=lambda d: d["id"]):
            data, media_type = importer.ai_input_of(store.get_document(d["id"]))
            docs.append({"title": f'{importer.REFERENCE_KINDS[kind]}：{d["title"]}{_approval_mark(d)}', "data": data,
                         "media_type": media_type, "stable": True})
    if mode == "finance":
        # 見積書は読み取った金額・内訳を文字で渡す（元のファイルまで送ると重くなるため）
        lines = [f'・{e["meeting_name"]}／{e["title"]}（見積日 {e["meeting_date"] or "不明"}）: '
                 f'税込 {e["details"].get("total_with_tax", 0):,} 円、工期 {e["details"].get("period") or "不明"}、'
                 f'別途 {e["details"].get("exclusions") or "記載なし"}' for e in store.list_documents("estimate")]
        docs += [{**d, "stable": True} for d in _text_doc("見積書の一覧（読み取った金額）", lines)]

    picked = retrieval.select_minutes(question)
    standard_used: list[str] = []
    laws_used: list[dict] = []
    if mode == "rules":
        # アプリに組み込んだ標準管理規約（組合の設定で選んだ型）から、質問に関係する条とコメントを渡す
        std_type = store.get_settings()["standard_type"]
        text, standard_used = standard_rules.excerpt(std_type, picked["terms"])
        name = standard_rules.info(std_type)
        docs.append({"title": f'{name["title"]}（{name["version"]}・抜粋）', "data": text.encode("utf-8"),
                     "media_type": "text/plain"})
        # 組み込みの法律（区分所有法・マンション管理適正化法）から、関係する条を渡す
        for law_id, text, used in laws.excerpt_all(picked["terms"]):
            law = laws.info(law_id)
            docs.append({"title": f'{law["title"]}（{law["version"]}・抜粋）', "data": text.encode("utf-8"),
                         "media_type": "text/plain"})
            laws_used.append({**law, "articles": used})
    for m in picked["full"]:
        docs.append({"title": f'議事録：{m["meeting_name"]}／{m["title"]}（{m["meeting_date"] or "日付不明"}）',
                     "data": m["full_text"].encode("utf-8"), "media_type": "text/plain"})
    docs += _text_doc("そのほかの関係しそうな議事録の決定事項", [
        f'・{m["meeting_date"] or "日付不明"} {m["meeting_name"]}／{m["title"]}：{"／".join(m["decisions"])}'
        for m in picked["decisions"]])
    _check_size(docs)
    info = {"total": picked["total"], "full": [f'{m["meeting_date"] or "日付不明"} {m["title"]}' for m in picked["full"]],
            "decisions": len(picked["decisions"]), "terms": picked["terms"]}
    if mode == "rules":
        info["standard"] = {**standard_rules.info(store.get_settings()["standard_type"]), "articles": standard_used}
        info["laws"] = laws_used
    return docs, info


def _approval_mark(doc: dict) -> str:
    """資料名に付ける「総会で承認済み」の印（AI が確定の数字か案かを区別できるように）。"""
    if doc["details"].get("source_minutes_id"):
        return "【総会で承認済み・総会議事録から抜き出し】"
    if approved := doc["details"].get("approved_by"):
        return "【総会で承認済み：" + "、".join(f'{a["meeting_date"]} {a["meeting_title"]}' for a in approved) + "】"
    return ""


def _check_size(docs: list[dict]) -> None:
    total = sum(len(d["data"]) * (1 if d["media_type"] == "text/plain" else 1.34) for d in docs)
    if total > MAX_REQUEST_BYTES:
        raise HTTPException(400, f"資料が多すぎて一度に AI に渡せません（約 {total / 1024 / 1024:.0f}MB）。"
                                 "使わない資料を削除するか、PDF を分けて登録してください")


class Question(BaseModel):
    question: str
    mode: str = "rules"  # decisions（過去の決議）/ rules（規約・法令）/ finance（財政）
    deep: bool = False   # true なら高性能（高価）なモデルで「詳しく検討」


@app.post("/api/ask")
def ask(q: Question):
    """2. 過去の決議を確認／4. 規約・法令を踏まえて相談／5. 財政状況を踏まえて相談。"""
    question = q.question.strip()
    if not question:
        raise HTTPException(400, "質問を入力してください")
    if q.mode not in ai.QA_SYSTEMS:
        raise HTTPException(400, "質問の種類が正しくありません")
    try:
        docs, info = _sources(q.mode, question)
    except importer.ImportFileError as e:
        raise HTTPException(400, str(e))
    note = (f"議事録は全 {info['total']} 件のうち、質問に関係しそうな {len(info['full'])} 件の本文と、"
            f"{info['decisions']} 件の決定事項を渡しています。渡していない議事録に関係する記録がある可能性もあります。")
    answer = call_ai(ai.answer_question, question, q.mode, docs, q.deep, note)
    return {**answer.model_dump(), "sources": len(docs), "minutes": info, "model": ai.model_for("qa_deep" if q.deep else "qa")}


@app.get("/api/estimates")
def list_estimates():
    """3. 修繕見積書。工事名ごと。"""
    return store.list_documents("estimate")


@app.post("/api/estimates")
async def add_estimate(file: UploadFile = File(...), project: str = Form("")):
    data, _ = await read_upload(file, ACCEPT)
    doc, created = call_ai(importer.import_estimate, data, file.filename, project)
    return {**doc, "duplicate": not created}


class CompareRequest(BaseModel):
    ids: list[int]
    viewpoint: str = ""


@app.post("/api/estimates/compare")
def compare_estimates(req: CompareRequest):
    docs = [store.get_document(i) for i in req.ids]
    docs = [d for d in docs if d and d["kind"] == "estimate"]
    if len(docs) < 2:
        raise HTTPException(400, "比べる見積書を2件以上選んでください")
    try:
        items = [{"title": d["title"], "details": d["details"], **dict(zip(("data", "media_type"), importer.ai_input_of(d)))}
                 for d in docs]
    except importer.ImportFileError as e:
        raise HTTPException(400, str(e))
    total = sum(len(i["data"]) * (1 if i["media_type"] == "text/plain" else 1.34) for i in items)
    if total > MAX_REQUEST_BYTES:
        raise HTTPException(400, "見積書が大きすぎて一度に比べられません。件数を減らしてください")
    projects = sorted({d["meeting_name"] for d in docs})
    text = call_ai(ai.compare_estimates, "・".join(projects), items, req.viewpoint.strip())
    return {"text": text}


# ---------------------------------------------------------------- 課題3：MeetMemo（文字起こし → 議事録案・対応事項）
# MeetMemo が作るのは議事録案（下書き）で、議事録の一覧・質問・Excel 出力には含めない。
# 3名の確認と署名人の署名を経た正式な議事録は、「議事録」タブで取り込む。

class Member(BaseModel):
    name: str
    email: str = ""


class MeetMemoRequest(BaseModel):
    meeting_name: str
    meeting_date: str
    members: list[Member]
    transcript: str


@app.post("/api/meetmemo")
def meetmemo(req: MeetMemoRequest):
    if not req.transcript.strip():
        raise HTTPException(400, "文字起こしのテキストを入力してください")
    _check_meeting_name(req.meeting_name, allow_other=True)  # 登録していない会議は「その他」で作れる
    result = call_ai(ai.create_minutes_from_transcript, req.transcript, req.meeting_name, req.meeting_date,
                     [m.name for m in req.members])
    doc_id = store.add_document(
        "draft", result.title, meeting_name=req.meeting_name, meeting_date=req.meeting_date,
        agenda=result.agenda, decisions=result.decisions, summary=result.summary,
        full_text=result.minutes_markdown, source="meetmemo")
    emails = {m.name: m.email for m in req.members}
    for t in result.tasks:
        store.add_task(doc_id, t.assignee, t.description, t.due_date, emails.get(t.assignee, ""))
    return {"document": store.get_document(doc_id), "tasks": [t for t in store.list_tasks() if t["document_id"] == doc_id]}


@app.get("/api/drafts")
def list_drafts():
    return store.list_documents("draft")


def _get_draft(doc_id: int) -> dict:
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] != "draft":
        raise HTTPException(404, "見つかりません")
    return doc


@app.get("/api/drafts/{doc_id}")
def get_draft(doc_id: int):
    return _get_draft(doc_id)


@app.get("/api/documents/{doc_id}/docx")
def download_docx(doc_id: int):
    """AI が作った下書き（議事録案・議案書案・引継ぎ書）を Word で出力する。"""
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] not in outputs.DOCX_NOTES:
        raise HTTPException(404, "見つかりません")
    label = {"draft": "議事録案", "agenda": "議案書案", "handover": "引継ぎ書"}[doc["kind"]]
    name = quote("_".join(filter(None, [label, doc["meeting_name"], doc["meeting_date"]])) + ".docx")
    return Response(outputs.build_docx(doc),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})


@app.get("/api/tasks")
def list_tasks():
    return store.list_tasks()


class TaskUpdate(BaseModel):
    status: str | None = None
    assignee: str | None = None
    email: str | None = None
    due_date: str | None = None
    progress: str | None = None
    checked: bool | None = None  # true で「確認した」日時を今にする（メール以外で確認したとき）


@app.patch("/api/tasks/{task_id}")
def update_task(task_id: int, upd: TaskUpdate):
    if store.get_task(task_id) is None:
        raise HTTPException(404, "対応事項が見つかりません")
    if upd.status not in (None, "open", "done"):
        raise HTTPException(400, "status は open か done です")
    fields = upd.model_dump(exclude_none=True, exclude={"checked"})
    if upd.checked:
        fields["checked_at"] = store.now()
    store.update_task(task_id, **fields)
    return store.get_task(task_id)


@app.post("/api/tasks/{task_id}/notify")
def notify_task(task_id: int):
    """担当者にメールで通知する。メールの設定が無ければ、送らずに文面だけ返す。"""
    task = store.get_task(task_id)
    if task is None:
        raise HTTPException(404, "対応事項が見つかりません")
    subject, body = outputs.task_mail(task)
    if not task["email"]:
        return {"sent": False, "reason": "担当者のメールアドレスが登録されていません", "subject": subject, "body": body}
    if not outputs.mail_configured():
        return {"sent": False, "reason": "メール送信の設定（.env）がないため、文面の確認だけです", "subject": subject, "body": body}
    try:
        outputs.send_mail(task["email"], subject, body)
    except (smtplib.SMTPException, OSError) as e:
        logger.error("通知メールを送れませんでした: %s", e)
        raise HTTPException(502, "メールを送れませんでした。.env の Gmail の設定を確認してください")
    store.update_task(task_id, notified_at=store.now())
    logger.info("対応事項 %d を通知しました", task_id)
    return {"sent": True, "subject": subject, "body": body}


# ---------------------------------------------------------------- 対応事項：次回理事会の議案書案・担当者への進捗確認・理事長の引継ぎ

def _text_doc(title: str, lines: list[str]) -> list[dict]:
    """文字だけの資料を1つ作る（中身が無ければ空のリスト）。"""
    return [{"title": title, "data": "\n".join(lines).encode("utf-8"), "media_type": "text/plain"}] if lines else []


def _minutes_docs(minutes: list[dict], limit: int, label: str = "議事録") -> list[dict]:
    """新しい順に limit 件の本文。"""
    docs = []
    for m in sorted(minutes, key=lambda m: (m["meeting_date"], m["id"]), reverse=True)[:limit]:
        full = store.get_document(m["id"])
        if full["full_text"]:
            docs.append({"title": f'{label}：{m["meeting_name"]}／{m["title"]}（{m["meeting_date"] or "日付不明"}）',
                         "data": full["full_text"].encode("utf-8"), "media_type": "text/plain"})
    return docs


def _minutes_index(minutes: list[dict]) -> list[str]:
    return [f'・{m["meeting_date"] or "日付不明"} {m["meeting_name"]}／{m["title"]}：決定事項 '
            f'{"／".join(m["decisions"]) or "なし"}' for m in sorted(minutes, key=lambda m: m["meeting_date"])]


def _tasks_lines(tasks: list[dict]) -> list[str]:
    return [f'・［{"完了" if t["status"] == "done" else "未完了"}］{t["description"]}（担当 {t["assignee"]}／期限 '
            f'{t["due_date"] or "未定"}／{t["meeting_title"]}）{"　進捗：" + t["progress"] if t["progress"] else ""}'
            for t in tasks]


def _reference_docs(kind: str) -> list[dict]:
    docs = []
    for d in sorted(store.list_documents(kind), key=lambda d: d["id"]):
        data, media_type = importer.ai_input_of(store.get_document(d["id"]))
        docs.append({"title": f'{importer.REFERENCE_KINDS[kind]}：{d["title"]}', "data": data, "media_type": media_type})
    return docs


# ---- 組合ごとの設定（会計年度・総会の段取り）

@app.get("/api/settings")
def get_settings():
    st = store.get_settings()
    # 画面に出す、選べる標準管理規約の型と版
    return {**st, "standard_types": [standard_rules.info(t) for t in standard_rules.TYPES]}


class Settings(BaseModel):
    fiscal_start_month: int
    gm_prepare_weeks: int
    gm_approve_weeks: int
    gm_audit_weeks: int
    gm_distribute_weeks: int
    board_distribute_weeks: int
    custom_meetings: list[str] = []
    standard_type: str = standard_rules.DEFAULT_TYPE


@app.put("/api/settings")
def save_settings(st: Settings):
    names = [n.strip() for n in st.custom_meetings if n.strip()]
    if len(names) > store.MAX_CUSTOM_MEETINGS:
        raise HTTPException(400, f"理事会・総会のほかの会議は {store.MAX_CUSTOM_MEETINGS} つまでです")
    if len(set(names)) != len(names):
        raise HTTPException(400, "同じ会議名が2回登録されています")
    for n in names:
        if n in store.FIXED_MEETINGS or n == store.OTHER_MEETING:
            raise HTTPException(400, f"「{n}」は最初から用意されているので、登録しなくて大丈夫です")
        if len(n) > 20:
            raise HTTPException(400, f"会議名「{n[:20]}…」が長すぎます（20文字まで）")
    # 使っている会議名を消すと、その議事録がどの会議にも入らなくなるので、先に会議名を付け替えてもらう
    for old in store.get_settings()["custom_meetings"]:
        if old not in names and (count := store.count_by_meeting(old)):
            raise HTTPException(400, f"「{old}」の議事録などが {count} 件あるので消せません。"
                                     "先に議事録を開いて「会議名・日付を直す」で別の会議に付け替えてください")
    st.custom_meetings = names
    if not 1 <= st.fiscal_start_month <= 12:
        raise HTTPException(400, "会計年度の始まりの月は 1〜12 で指定してください")
    if not (26 >= st.gm_prepare_weeks > st.gm_approve_weeks > st.gm_audit_weeks > st.gm_distribute_weeks >= 1):
        raise HTTPException(400, "総会の段取りは「作る → 理事会で承認 → 監事の監査 → 配布」の順に、週の数が小さくなるようにしてください（1〜26週）")
    if st.standard_type not in standard_rules.TYPES:
        raise HTTPException(400, "標準管理規約の型は、単棟型・団地型・複合用途型から選んでください")
    if not 1 <= st.board_distribute_weeks <= 8:
        raise HTTPException(400, "理事会の議案書の配布は 1〜8 週間前で指定してください")
    store.save_settings(st.model_dump())
    return get_settings()


def fiscal_year_of(d: date, start_month: int) -> int:
    """その日が入る会計年度（始まりの年で呼ぶ。6月始まりなら 2027年8月は 2027年度）。"""
    return d.year if d.month >= start_month else d.year - 1


def fiscal_label(year: int, start_month: int) -> str:
    end_month = start_month - 1 or 12
    end_year = year + 1 if start_month > 1 else year
    return f"{year}年度（{year}年{start_month}月〜{end_year}年{end_month}月）"


# ---- 次回の議案書（総会は予算案も）

class NextMeeting(BaseModel):
    meeting_name: str = "理事会"
    meeting_date: str  # YYYY-MM-DD
    assignee: str = "理事長"
    email: str = ""
    budget_year: int | None = None  # 総会：予算案の対象年度（省略すると開催日から決める）


def _estimates_lines() -> list[str]:
    return [f'・{e["meeting_name"]}／{e["title"]}（見積日 {e["meeting_date"] or "不明"}）：税込 '
            f'{e["details"].get("total_with_tax", 0):,} 円、工期 {e["details"].get("period") or "不明"}'
            for e in store.list_documents("estimate")]


def _board_agenda(req: NextMeeting, name: str, held: date, settings: dict) -> dict:
    distribute_by = (held - timedelta(weeks=settings["board_distribute_weeks"])).isoformat()
    minutes = store.list_documents("minutes")
    same = [m for m in minutes if m["meeting_name"] == name] or minutes
    try:
        docs = (_minutes_docs(same, 5)
                + _text_doc(f"{name}の議事録の一覧（決定事項）", _minutes_index(same))
                + _minutes_docs(store.list_documents("draft"), 2, "議事録案（未確定）")
                + _text_doc("未完了の作業（理事会で決議したもの）",
                            _tasks_lines([t for t in store.list_tasks() if t["status"] == "open"]))
                + _reference_docs("bylaws"))
    except importer.ImportFileError as e:
        raise HTTPException(400, str(e))
    _check_size(docs)
    text = call_ai(ai.create_agenda, name, req.meeting_date, distribute_by, docs)
    doc_id = store.add_document("agenda", f"{name} 議案書（案）", meeting_name=name, meeting_date=req.meeting_date,
                                full_text=text, source="ai")
    store.add_task(doc_id, req.assignee.strip() or "理事長",
                   f"{name}（{req.meeting_date}）の議案書を確認・修正し、役員に配布する", distribute_by, req.email.strip())
    return {"document": store.get_document(doc_id), "budget": None}


def _general_meeting(req: NextMeeting, held: date, settings: dict) -> dict:
    """総会：予算案と議案書の案を作り、段取り（作る→理事会で承認→監事の監査→配布）を対応事項にする。"""
    start = settings["fiscal_start_month"]
    year = req.budget_year or fiscal_year_of(held, start)
    label, settled = fiscal_label(year, start), fiscal_label(year - 1, start)
    minutes = store.list_documents("minutes")
    general = [m for m in minutes if m["meeting_name"] == "総会"]
    try:
        finance = _reference_docs("finance")
        common = (finance
                  + _text_doc("見積書の一覧", _estimates_lines())
                  + _text_doc("議事録の一覧（決定事項）", _minutes_index(minutes))
                  + _minutes_docs(minutes, 8))
        budget_docs = common
        _check_size(budget_docs)
        budget = call_ai(ai.create_budget, label, settled, budget_docs).model_dump()
        budget_title = f"{year}年度 予算案（案）"
        budget_full = outputs.budget_text(f"{label} 予算案（案）", budget)
        budget_id = store.add_document("budget", budget_title, meeting_name="総会", meeting_date=req.meeting_date,
                                       full_text=budget_full, source="ai", details=budget)
        agenda_docs = (common
                       + _minutes_docs(general, 1, "前回の総会の議事録")
                       + _text_doc("予算案（下書き）", budget_full.splitlines())
                       + _text_doc("未完了の作業", _tasks_lines([t for t in store.list_tasks() if t["status"] == "open"]))
                       + _reference_docs("bylaws"))
    except importer.ImportFileError as e:
        raise HTTPException(400, str(e))
    _check_size(agenda_docs)
    due = {k: (held - timedelta(weeks=settings[k])).isoformat()
           for k in ("gm_prepare_weeks", "gm_approve_weeks", "gm_audit_weeks", "gm_distribute_weeks")}
    note = f"予算案の対象: {label}／決算の対象: {settled}"
    text = call_ai(ai.create_agenda, "総会", req.meeting_date, due["gm_distribute_weeks"], agenda_docs, note)
    doc_id = store.add_document("agenda", "総会 議案書（案）", meeting_name="総会", meeting_date=req.meeting_date,
                                full_text=text, source="ai", details={"budget_id": budget_id, "fiscal_year": year})
    who, email = req.assignee.strip() or "理事長", req.email.strip()
    for key, text_ in [
        ("gm_prepare_weeks", f"総会（{req.meeting_date}）の議案書・{year}年度予算案の下書きを確認・修正する"),
        ("gm_approve_weeks", f"理事会で総会（{req.meeting_date}）の議案書・{year}年度予算案を承認する"),
        ("gm_audit_weeks", f"監事に{year - 1}年度の会計（決算）と総会の議案書の監査を受ける"),
        ("gm_distribute_weeks", f"総会（{req.meeting_date}）の招集通知・議案書を組合員に配布する（郵送の日数を見込む）"),
    ]:
        store.add_task(doc_id, who, text_, due[key], email)
    return {"document": store.get_document(doc_id), "budget": store.get_document(budget_id)}


@app.post("/api/next-meeting")
def next_meeting(req: NextMeeting):
    """次回の議案書（案）を AI で作り、準備の対応事項を登録する。総会は予算案も作り、段取りごとの対応事項にする。"""
    try:
        held = date.fromisoformat(req.meeting_date)
    except ValueError:
        raise HTTPException(400, "開催日を YYYY-MM-DD の形で指定してください")
    name = _check_meeting_name(req.meeting_name.strip() or "理事会")
    settings = store.get_settings()
    return _general_meeting(req, held, settings) if name == "総会" else _board_agenda(req, name, held, settings)


@app.get("/api/budgets")
def list_budgets():
    return store.list_documents("budget")


@app.get("/api/documents/{doc_id}/xlsx")
def download_budget_xlsx(doc_id: int):
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] != "budget":
        raise HTTPException(404, "見つかりません")
    name = quote(f"{doc['title']}.xlsx")
    return Response(outputs.build_budget_xlsx(doc["title"], doc["details"]),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})


@app.get("/api/agendas")
def list_agendas():
    return store.list_documents("agenda")


@app.get("/api/handover/notes")
def list_notes():
    return store.list_notes()


class Note(BaseModel):
    content: str
    author: str = ""


@app.post("/api/handover/notes")
def add_note(note: Note):
    if not note.content.strip():
        raise HTTPException(400, "引継ぎ事項を入力してください")
    store.add_note(note.content.strip(), note.author.strip())
    return store.list_notes()


@app.delete("/api/handover/notes/{note_id}")
def delete_note(note_id: int):
    if not store.delete_note(note_id):
        raise HTTPException(404, "見つかりません")
    return {"ok": True}


class HandoverRequest(BaseModel):
    from_name: str = ""
    to_name: str = ""


@app.post("/api/handover")
def create_handover(req: HandoverRequest):
    """書き溜めた引継ぎ事項・議事録・対応事項・見積書・財政資料から、AI が引継ぎ書を作る。"""
    minutes = store.list_documents("minutes")
    estimates = [f'・{e["meeting_name"]}／{e["title"]}（見積日 {e["meeting_date"] or "不明"}）：税込 '
                 f'{e["details"].get("total_with_tax", 0):,} 円' for e in store.list_documents("estimate")]
    notes = [f'・{n["content"]}（{n["created_at"][:10]}{"　" + n["author"] if n["author"] else ""}）'
             for n in reversed(store.list_notes())]
    try:
        docs = (_text_doc("前任者が書き溜めた引継ぎ事項", notes)
                + _text_doc("理事会で決議した作業（対応事項）", _tasks_lines(store.list_tasks()))
                + _text_doc("議事録の一覧（決定事項）", _minutes_index(minutes))
                + _minutes_docs(minutes, 6)
                + _minutes_docs(store.list_documents("draft"), 2, "議事録案（未確定）")
                + _text_doc("見積書の一覧", estimates)
                + _reference_docs("finance") + _reference_docs("bylaws"))
    except importer.ImportFileError as e:
        raise HTTPException(400, str(e))
    _check_size(docs)
    text = call_ai(ai.create_handover, req.from_name.strip(), req.to_name.strip(), docs)
    doc_id = store.add_document("handover", f"理事長 引継ぎ書（{date.today().isoformat()}）",
                                meeting_date=date.today().isoformat(), full_text=text, source="ai")
    return store.get_document(doc_id)


@app.get("/api/handovers")
def list_handovers():
    return store.list_documents("handover")


@app.get("/api/ai-documents/{doc_id}")
def get_ai_document(doc_id: int):
    doc = store.get_document(doc_id)
    if doc is None or doc["kind"] not in ("agenda", "handover", "budget"):
        raise HTTPException(404, "見つかりません")
    return doc


class ProgressCheck(BaseModel):
    assignee: str


@app.post("/api/tasks/check")
def check_progress(req: ProgressCheck):
    """担当者に、未完了の作業の進み具合を1通のメールでまとめて尋ねる。メールの設定が無ければ文面だけ返す。"""
    tasks = [t for t in store.list_tasks() if t["status"] == "open" and t["assignee"] == req.assignee]
    if not tasks:
        raise HTTPException(400, "この担当者の未完了の作業はありません")
    subject, body = outputs.progress_mail(req.assignee, tasks)
    email = next((t["email"] for t in tasks if t["email"]), "")
    result = {"subject": subject, "body": body, "count": len(tasks), "email": email}
    if not email:
        return {**result, "sent": False, "reason": "担当者のメールアドレスが登録されていません。文面をコピーして、LINE などで送ってください"}
    if not outputs.mail_configured():
        return {**result, "sent": False, "reason": "メール送信の設定（.env）がないため、文面の確認だけです"}
    try:
        outputs.send_mail(email, subject, body)
    except (smtplib.SMTPException, OSError) as e:
        logger.error("進捗確認のメールを送れませんでした: %s", e)
        raise HTTPException(502, "メールを送れませんでした。.env の Gmail の設定を確認してください")
    for t in tasks:
        store.update_task(t["id"], checked_at=store.now())
    logger.info("%s さんに進捗を確認しました（%d 件）", req.assignee, len(tasks))
    return {**result, "sent": True}


# ---------------------------------------------------------------- 出力：Excel

@app.get("/api/export.xlsx")
def export_excel():
    data = outputs.build_excel(store.list_documents("minutes"), store.list_tasks(), store.list_documents("estimate"))
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="rijikai_index.xlsx"'})


# ---------------------------------------------------------------- 画面の配信（公開用）

# 画面をビルド済み（frontend/dist）なら、API と同じサーバーから配信する。
# どの /api/... にも当たらなかったものだけがここに来るよう、必ずいちばん最後に置く
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
