"""Claude API を使う処理（議事録の読み取り・質問への回答・録音の文字起こしからの議事録作成）。

API キーなどの認証情報が無いときは「デモモード」で動き、AI を呼ばずに見本の結果を返す。
画面と処理の流れを、キーを用意する前に確かめられるようにするため。
"""

import base64
import os
from datetime import date
from pathlib import Path

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, create_model

from .store import OTHER_MEETING

# anthropic の読み込みは約2秒かかるため、AI を初めて使うときまで遅らせる（サーバーの起動を速くする）
if TYPE_CHECKING:
    import anthropic

# 作業ごとに使うモデル。費用と品質のかね合いで分け、.env の環境変数で変えられる
TASK_MODELS = {
    "import": ("AI_MODEL_IMPORT", "claude-haiku-5-5"),      # 議事録の取り込み（索引づくり・紙の文字起こし）
    "reread": ("AI_MODEL_REREAD", "claude-sonnet-5-5"),     # 読み取り直し（安いモデルで読めなかったもの）
    "estimate": ("AI_MODEL_ESTIMATE", "claude-sonnet-5-5"), # 見積書の読み取り（金額の読み違いを避ける）
    "keywords": ("AI_MODEL_KEYWORDS", "claude-haiku-5-5"),  # 質問から、議事録を探す言葉を作る
    "qa": ("AI_MODEL_QA", "claude-sonnet-5-5"),             # 質問への回答
    "qa_deep": ("AI_MODEL_QA_DEEP", "claude-opus-5-5"),     # 質問への回答（「詳しく検討」）
    "compare": ("AI_MODEL_COMPARE", "claude-sonnet-5-5"),   # 見積書の比較
    "meetmemo": ("AI_MODEL_MEETMEMO", "claude-sonnet-5-5"), # 文字起こし → 議事録案・対応事項
    "write": ("AI_MODEL_WRITE", "claude-opus-5-5"),         # 議案書・予算案・引継ぎ書（年に数回・品質優先）
}
# 安全上の理由で回答が拒否されたとき、サーバー側で既定の代替モデルに切り替える（対応しているモデルだけ）
FALLBACK_BETA = "server-side-fallback-2026-07-01"
SERVER_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"}


def model_for(task: str) -> str:
    env, default = TASK_MODELS[task]
    return os.getenv(env) or default

_client: "anthropic.Anthropic | None" = None


def is_demo_mode() -> bool:
    """認証情報が見つからなければデモモード。AI_MODE=demo で強制的にデモにもできる。"""
    if os.getenv("AI_MODE", "").lower() == "demo":
        return True
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        return False
    # `ant auth login` で保存したプロファイル
    return not (Path.home() / ".config" / "anthropic").exists()


def client() -> "anthropic.Anthropic":
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic()
    return _client


class AIRefusedError(Exception):
    """AI が回答を断った（安全上の理由）。"""


def _check_refusal(response, model: str) -> None:
    if response.stop_reason == "refusal":
        hint = "" if model in SERVER_FALLBACK_MODELS else "（議事録なら「読み取り直し」で、別のモデルで読み直せます）"
        raise AIRefusedError(f"AI がこの内容の処理を断りました。内容を確認して、もう一度試してください。{hint}")


def _request(task: str, *, max_tokens: int, effort: str, output_format=None, **kwargs):
    """作業に合ったモデルで Claude を呼ぶ。使った量は usage.py で記録する。"""
    from . import usage  # usage は store を使うので、ここで読み込む
    model = model_for(task)
    params = {"model": model, "max_tokens": max_tokens, "output_config": {"effort": effort}, **kwargs}
    if model in SERVER_FALLBACK_MODELS:
        params |= {"betas": [FALLBACK_BETA], "fallbacks": "default"}
    if output_format is not None:
        response = client().beta.messages.parse(output_format=output_format, **params)
    else:
        response = client().beta.messages.create(**params)
    usage.record(task, response)
    _check_refusal(response, model)
    return response


# ---------------------------------------------------------------- 入力ファイルを Claude に渡す形にする

SUPPORTED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


def file_block(data: bytes, media_type: str, title: str | None = None, citations: bool = False) -> dict:
    """PDF・画像・テキストを、Claude に渡すコンテンツブロックにする。"""
    if media_type == "application/pdf":
        block = {"type": "document",
                 "source": {"type": "base64", "media_type": "application/pdf",
                            "data": base64.standard_b64encode(data).decode()}}
    elif media_type in SUPPORTED_IMAGE_TYPES:
        return {"type": "image",
                "source": {"type": "base64", "media_type": media_type,
                           "data": base64.standard_b64encode(data).decode()}}
    else:
        block = {"type": "document",
                 "source": {"type": "text", "media_type": "text/plain", "data": data.decode("utf-8")}}
    if title:
        block["title"] = title
    if citations:
        block["citations"] = {"enabled": True}
    return block


# ---------------------------------------------------------------- 課題2：紙の議事録を読み取って索引を付ける

class ApprovedFinance(BaseModel):
    """総会で審議した予算・決算の議案（財政資料として別にも登録するため）。"""
    kind: Literal["予算", "決算"]
    term_number: int | None = Field(description="第何期の予算・決算か（第20期なら 20）。書かれていなければ null")
    fiscal_year: int | None = Field(
        description="対象の会計年度の始まりの年（西暦）。令和7年度なら 2025。期しか書かれておらず分からなければ null")
    label: str = Field(description="議案の名前（例: 第1号議案 第20期決算報告承認の件）")
    result: Literal["承認", "否決", "継続審議", "その他"] = Field(description="採決の結果")
    text: str = Field(description="議事録のうち、この議案の部分（説明・金額・質疑・採決の結果）を省略せずに書き写したもの")


class MinutesIndex(BaseModel):
    """索引用の情報（本文の文字起こしを含まない）。"""
    document_type: Literal["議事録", "規約", "標準管理規約", "見積書", "財政資料"] = Field(
        description="文書の種類。会議の記録なら「議事録」。この組合の管理規約・使用細則・規程・協定なら「規約」。"
                    "国土交通省のマンション標準管理規約なら「標準管理規約」。工事・修繕の見積書なら「見積書」。"
                    "決算書・予算書・収支報告・長期修繕計画など組合のお金の資料なら「財政資料」")
    meeting_name: str = Field(
        description="会議の分類。理事会（定例・臨時を含む）／総会（定期総会・通常総会・臨時総会を含む）／組合が登録した会議／どれにも当たらなければその他")
    meeting_date: str = Field(description="開催日（YYYY-MM-DD）。読み取れなければ空文字")
    title: str = Field(description="この回の表題。総会は定期か臨時かが分かるように書く（例: 第12回理事会、第20期定期総会、臨時総会）")
    agenda: list[str] = Field(description="議案・議題の一覧")
    decisions: list[str] = Field(description="決議・決定事項の一覧")
    summary: str = Field(description="3〜5文の要約")
    approved_finance: list[ApprovedFinance] = Field(
        description="総会で審議した予算・決算の議案。総会以外の会議や、予算・決算の議案がなければ空")


class MinutesInfo(MinutesIndex):
    full_text: str = Field(description="議事録の本文をすべて文字に起こしたもの（手書きや印影は［判読不能］などと書く）")


MINUTES_SYSTEM = """あなたはマンション管理組合の書類整理を手伝う担当者です。
渡された議事録（スキャン画像・PDF、または Word・Excel から取り出したテキスト）を読み、索引用の情報を作ります。
画像・PDF のときは本文の文字起こしも作ります。
- まず document_type を決めます。議事録の欄から、議事録以外の文書が取り込まれることがあります。
  - 規約：この組合の管理規約・使用細則・規程・協定など、決まりそのもの（条文が並ぶ文書）。
  - 標準管理規約：国土交通省の「マンション標準管理規約」（とそのコメント）。
  - 見積書：工事・修繕・点検などの業者の見積書。
  - 財政資料：決算書・予算書・収支報告・長期修繕計画など、組合のお金の資料。
  - 議事録：会議の記録。規約の改正や見積書の比較、予算案を話し合った会議の記録も「議事録」です。
  議事録以外のときは、title に文書の名前（例: 〇〇マンション管理規約、〇〇工業 外壁改修工事見積書）だけを書き、
  ほかの項目は空（meeting_name は「その他」）、full_text も空にします（元のファイルを保管して使うため、書き写しは不要です）。
- meeting_name は、指示に書かれた「会議の分類」のどれかに分けます。
  - 理事会：定例理事会・臨時理事会を含みます。
  - 総会：定期総会・通常総会・臨時総会を含みます。定期か臨時かは title に残します。
  - 組合が登録した会議（あれば）：その名前の会議です。
  - どれにも当たらない会議（委員会など）は「その他」にし、無理に当てはめません。
- 総会の議事録では、予算・決算の議案（決算報告・予算案の承認など）を approved_finance に入れます。
  議案ごとに、議事録のその部分を省略せずに text に書き写します（金額の表があれば表の数字も）。総会以外では空にします。
- 開催日が和暦なら西暦に直します。読み取れない項目は推測で埋めず、空にします。"""


def _with_categories(model: type[BaseModel], categories: tuple[str, ...]) -> type[BaseModel]:
    """meeting_name を、この組合の会議の分類（＋その他）からしか選べないようにしたモデルを作る。"""
    field = model.model_fields["meeting_name"]
    return create_model(model.__name__, __base__=model,
                        meeting_name=(Literal[categories + (OTHER_MEETING,)], Field(description=field.description)))


def extract_minutes(data: bytes, media_type: str, filename: str, categories: tuple[str, ...],
                    task: str = "import") -> MinutesInfo:
    """議事録の索引情報を取り出す。

    テキスト（Word・Excel から取り出したものを含む）は、その文字をそのまま本文にする。
    AI には索引だけを作らせ、本文を書き写させないことで、費用と時間を抑える。
    """
    is_text = media_type == "text/plain"
    if is_demo_mode():
        demo = _demo_minutes(filename, categories[0])
        if is_text:
            demo.full_text = data.decode("utf-8")
        return demo
    response = _request(task, max_tokens=32000, effort="low" if is_text else "medium",
        system=MINUTES_SYSTEM,
        messages=[{"role": "user", "content": [
            file_block(data, media_type),
            {"type": "text", "text": f"ファイル名: {filename}\n会議の分類: {'、'.join(categories + (OTHER_MEETING,))}\n\n"
                                     "この議事録の情報を取り出してください。"},
        ]}],
        output_format=_with_categories(MinutesIndex if is_text else MinutesInfo, categories),
    )
    result = response.parsed_output.model_dump()
    if is_text:
        result["full_text"] = data.decode("utf-8")
    return MinutesInfo(**result)


def _demo_minutes(filename: str, meeting_name: str) -> MinutesInfo:
    # ファイル名に「総会」があれば、総会の見本（予算・決算の承認つき）にする
    general = "総会" in Path(filename).stem
    finance = [
        ApprovedFinance(kind="決算", term_number=20, fiscal_year=2025, label="第1号議案 第20期決算報告承認の件", result="承認",
                        text="【デモモードの見本データです】第20期（2025年6月〜2026年5月）の収支決算を報告し、賛成多数で承認された。"
                             "管理費会計 収入 12,000,000円・支出 11,400,000円、修繕積立金会計 残高 85,000,000円。"),
        ApprovedFinance(kind="予算", term_number=21, fiscal_year=2026, label="第2号議案 第21期予算案承認の件", result="承認",
                        text="【デモモードの見本データです】第21期の予算案を説明し、賛成多数で承認された。"
                             "管理費会計 支出予算 11,800,000円、修繕積立金会計 支出予算 3,000,000円。"),
    ] if general else []
    return MinutesInfo(
        document_type="議事録",
        meeting_name="総会" if general else meeting_name,
        meeting_date=date.today().isoformat(),
        title=f"【デモ】{Path(filename).stem}",
        agenda=["大規模修繕工事の業者選定について", "駐輪場の使用ルールの見直し"],
        decisions=["修繕委員会で3社の見積もりを比較し、次回理事会に報告する"],
        summary="【デモモードの見本データです】API キーを設定すると、アップロードした議事録を AI が読み取って、ここに要約が入ります。",
        full_text="【デモモードの見本データです】ここに議事録の本文の文字起こしが入ります。",
        approved_finance=finance,
    )


# ---------------------------------------------------------------- 課題1：資料に基づいて質問に答える

_QA_COMMON = """あなたはマンション管理組合の理事会を補佐するアシスタントです。理事長などの役員からの質問に答えます。
共通の決まり:
- 結論を最初に短く書きます。
- 渡された文書に書かれていることは、その文書から引用して根拠を示します。
- 渡された文書に無いこと（法令・一般的な考え方など）は、「一般的には」のように区別して書きます。
- 文書に根拠が見当たらないときは、無理に答えを作らず「見当たらない」と書きます。
- 法令は改正されることがあります（例：区分所有法の改正）。法令に触れるときは、最新の条文や施行日を確認するよう添えます。
- 法的な判断が必要な内容では、マンション管理士・弁護士への確認を勧めます。
- 画面にそのまま表示するので、Markdown の記号（#、**、表）は使わず、見出しは【】、箇条書きは「・」で書きます。"""

QA_SYSTEMS = {
    # 2. 過去の決議内容を確認
    "decisions": _QA_COMMON + """

この質問では、渡された「過去の議事録」から、質問に関係する決議・決定事項を探して確認します。
- 関係する決議を、開催日の古い順に「開催日・会議名・決議の内容」で並べます。
- 同じ件で決議が変わってきた場合は、その経緯と、現在有効と考えられる決議を示します。
- 「継続審議」「次回報告」など、決着していない件はそう分かるように書きます。
- 議事録に無いことは推測しません。""",
    # 4. 規約・標準管理規約・法令・一般常識を踏まえて相談
    "rules": _QA_COMMON + """

この質問では、渡された「管理規約・細則」（当組合のもの）、「標準管理規約・参考資料」、「過去の議事録」を根拠に答えます。
- 根拠を【当組合の管理規約】【過去の議事録】【標準管理規約】【法令・一般的な考え方】に分けて示します。
- 当組合の規約と標準管理規約が違うときは、当組合の規約が優先されることを前提に、違いをはっきり指摘します。
- 規約・議事録・法令が食い違う、または判断が分かれる点があれば、はっきり指摘します。
- 標準管理規約は、アプリに入っている版（型と改正年月日が資料名にあります）の「関係する条文とコメントの抜粋」が渡されます。引用するときは「標準管理規約（単棟型）第〇条」のように型と条を示します。コメントは国の解説で、条文そのものとは区別して書きます。
- 区分所有法・マンション管理適正化法は、アプリに入っている現行の条文（施行日が資料名にあります）の抜粋が渡されます。法律を引用するときは「区分所有法第17条第1項」のように条と項を示し、条文に書かれていることと、解釈・一般的な考え方を区別します。
- 抜粋に無い条について書くときは、抜粋に無いことを断ったうえで、一般的な内容として区別して書きます。""",
    # 5. 財政状況を踏まえて相談
    "finance": _QA_COMMON + """

この質問では、渡された「財政資料」（決算書・予算書・修繕積立金の残高・長期修繕計画など）と「見積書」「管理規約・細則」「過去の議事録」を踏まえて答えます。
- 数字は資料から正確に引用し、どの資料の何年度の数字かを示します。計算した数字は計算式も書きます。
- 修繕積立金・管理費の残高、収支、長期修繕計画との差（不足・余裕）など、判断に必要な財政面の見通しを示します。
- 支出や値上げが必要になりそうな場合は、規約上の手続き（理事会決議か総会決議か）にも触れます。
- 財政資料が古い・不足している場合は、どの資料のいつ時点の数字かを明記し、最新の資料での確認を勧めます。
- 資料名に【総会で承認済み】とあるものは、総会で承認された確定の予算・決算です。その印がない予算・決算は、案や未承認の可能性があるので、そう断ってから使います。""",
}


class Answer(BaseModel):
    text: str
    citations: list[dict]


def answer_question(question: str, mode: str, documents: list[dict], deep: bool = False, note: str = "") -> Answer:
    """documents は {"title", "data", "media_type"} のリスト（質問が変わっても同じ並びにして、キャッシュを効かせる）。"""
    if is_demo_mode():
        return Answer(
            text=f"【デモモードの見本回答です】\n質問「{question}」を受け付けました。API キーを設定すると、"
                 f"登録済みの資料 {len(documents)} 件を根拠に AI が回答し、引用元を表示します。",
            citations=[{"document_title": "（見本）管理規約 第○条", "cited_text": "ここに根拠となる文章が表示されます。"}],
        )
    if not documents:
        return Answer(text="根拠にする資料がまだ登録されていません。先に登録してから質問してください。", citations=[])
    content = [file_block(d["data"], d["media_type"], title=d["title"],
                          citations=d["media_type"] not in SUPPORTED_IMAGE_TYPES) for d in documents]
    # 規約・財政資料など毎回同じ部分（stable）の終わりでキャッシュする。続けて質問すると、その部分が割安になる。
    # 議事録は質問ごとに選び直すので、キャッシュしない（書き込みの割増しだけかかるため）
    stable = [i for i, d in enumerate(documents) if d.get("stable")]
    if stable:
        content[stable[-1]]["cache_control"] = {"type": "ephemeral"}
    content.append({"type": "text", "text": f"今日の日付: {date.today().isoformat()}\n{note}\n\n質問: {question}"})

    response = _request("qa_deep" if deep else "qa", max_tokens=16000, effort="high",
        system=QA_SYSTEMS[mode],
        messages=[{"role": "user", "content": content}],
    )
    parts, citations = [], []
    for block in response.content:
        if block.type != "text":
            continue
        parts.append(block.text)
        for c in block.citations or []:
            citations.append({"document_title": getattr(c, "document_title", None) or "",
                              "cited_text": getattr(c, "cited_text", "")})
    return Answer(text="".join(parts), citations=citations)


# ---------------------------------------------------------------- 修繕見積書の読み取りと比較

class EstimateItem(BaseModel):
    name: str = Field(description="工事項目の名前（例: 外壁塗装、足場、共通仮設費）")
    amount: int = Field(description="金額（円、税抜。書かれていなければ 0）")


class EstimateInfo(BaseModel):
    vendor: str = Field(description="見積もりを出した業者名")
    project: str = Field(description="工事の名前（例: 大規模修繕工事、給水管更新工事）。既にある工事名と同じ工事ならその表記に合わせる")
    estimate_date: str = Field(description="見積日（YYYY-MM-DD）。分からなければ空文字")
    total_with_tax: int = Field(description="税込の合計金額（円）。書かれていなければ 0")
    total_without_tax: int = Field(description="税抜の合計金額（円）。書かれていなければ 0")
    items: list[EstimateItem] = Field(description="主な工事項目と金額（大項目でよい。多くても20項目程度）")
    period: str = Field(description="工期（例: 2027年4月〜9月、約5か月）。書かれていなければ空文字")
    warranty: str = Field(description="保証の内容・年数。書かれていなければ空文字")
    valid_until: str = Field(description="見積の有効期限。書かれていなければ空文字")
    exclusions: str = Field(description="別途工事・見積に含まれないもの・前提条件。書かれていなければ空文字")
    summary: str = Field(description="見積の特徴を2〜3文で")


ESTIMATE_SYSTEM = """あなたはマンション管理組合の修繕委員会を補佐するアシスタントです。
渡された修繕工事の見積書（PDF・写真・Excel などから取り出した文字）から、比較に必要な項目を取り出します。
- 金額は書かれている数字をそのまま使い、推測で埋めません。読めない・書かれていない項目は 0 か空文字にします。
- 「別途」「見積外」「含まない」などの記載は、漏らさず exclusions に書きます。"""


def extract_estimate(data: bytes, media_type: str, filename: str, existing_projects: list[str]) -> EstimateInfo:
    if is_demo_mode():
        stem = Path(filename).stem
        return EstimateInfo(
            vendor=f"【デモ】{stem}", project=existing_projects[0] if existing_projects else "大規模修繕工事",
            estimate_date=date.today().isoformat(), total_with_tax=33000000 + len(stem) * 100000,
            total_without_tax=30000000 + len(stem) * 90909,
            items=[EstimateItem(name="（見本）共通仮設・足場", amount=6000000),
                   EstimateItem(name="（見本）外壁塗装", amount=12000000)],
            period="（見本）約5か月", warranty="（見本）外壁5年", valid_until="", exclusions="（見本）植栽の移設は別途",
            summary="【デモモードの見本データです】API キーを設定すると、見積書から AI が金額や内訳を読み取ります。")
    projects = "、".join(existing_projects) if existing_projects else "（まだありません）"
    response = _request("estimate", max_tokens=16000, effort="medium",
        system=ESTIMATE_SYSTEM,
        messages=[{"role": "user", "content": [
            file_block(data, media_type),
            {"type": "text", "text": f"ファイル名: {filename}\n既にある工事名: {projects}\n\nこの見積書の情報を取り出してください。"},
        ]}],
        output_format=EstimateInfo,
    )
    return response.parsed_output


COMPARE_SYSTEM = """あなたはマンション管理組合の修繕委員会を補佐するアシスタントです。
同じ工事について複数の業者から取った見積書を比べ、理事会で検討するための比較資料を作ります。
書き方:
- 画面にそのまま表示するので、Markdown の記号（#、**、表）は使わず、見出しは【】、箇条書きは「・」で書きます。
- 【金額の比較】税込合計を安い順に並べ、最安との差額と割合を書きます。
- 【工事範囲・内訳の違い】ある業者にだけ含まれる項目、含まれない項目（別途工事）を指摘します。単純な合計額だけでは比べられない点をはっきり書きます。
- 【工期・保証・その他の条件】工期、保証、有効期限、支払条件などの違いを書きます。
- 【確認したほうがよい点】業者に問い合わせるべき点、金額が相場から外れていそうな項目を挙げます（相場は一般的な目安であることを断ります）。
- 【まとめ】どの業者が有利かは、範囲の違いを揃えたうえで判断すべきことを踏まえて、検討の方向性を書きます。業者を一方的に決めつけません。
- 見積書に書かれていないことは推測しません。"""


def compare_estimates(project: str, estimates: list[dict], viewpoint: str) -> str:
    """estimates は {"title", "data", "media_type", "details"} のリスト。比較の文章を返す。"""
    if is_demo_mode():
        rows = sorted(estimates, key=lambda e: e["details"].get("total_with_tax") or 0)
        lines = [f"・{e['title']}：税込 {e['details'].get('total_with_tax', 0):,} 円" for e in rows]
        return ("【デモモードの見本です】API キーを設定すると、AI が見積書の内容を比べて、"
                "金額・工事範囲・条件の違いと確認すべき点をまとめます。\n\n【金額の比較】\n" + "\n".join(lines))
    content = []
    for e in estimates:
        content.append(file_block(e["data"], e["media_type"], title=f"見積書：{e['title']}"))
    content.append({"type": "text", "text": f"工事名: {project}\n見積書の数: {len(estimates)}\n"
                    + (f"特に見てほしい点: {viewpoint}\n" if viewpoint else "")
                    + "\nこれらの見積書を比較してください。"})
    response = _request("compare", max_tokens=16000, effort="high",
        system=COMPARE_SYSTEM,
        messages=[{"role": "user", "content": content}],
    )
    return "".join(b.text for b in response.content if b.type == "text")


# ---------------------------------------------------------------- 課題3：MeetMemo（録音の文字起こし → 議事録案・対応事項）
# 作るのは議事録案（下書き）。理事長を含む3名が確認し、署名人が署名したものが正式な議事録になる

class Task(BaseModel):
    assignee: str = Field(description="担当者の名前。参加者一覧の表記に合わせる。決まっていなければ「未定」")
    description: str = Field(description="何をするか（具体的に）")
    due_date: str = Field(description="期限（YYYY-MM-DD）。発言から決められなければ空文字")


class MeetingMinutes(BaseModel):
    title: str = Field(description="表題（例: 第12回理事会）")
    agenda: list[str]
    decisions: list[str] = Field(description="決議・決定事項")
    summary: str = Field(description="3〜5文の要約")
    minutes_markdown: str = Field(description="理事会の議事録の書式（日時・出席者・議案・審議の経過・決議結果）で書いた議事録案（Markdown）")
    tasks: list[Task]


MEETMEMO_SYSTEM = """あなたはマンション管理組合の理事会の書記です。
会議の録音を文字起こししたテキストから、理事会の議事録案と、決まった対応事項の一覧を作ります。
- 対応事項は「誰が・何を・いつまでに」が分かるように書きます。担当者が決まらなかった対応事項は担当者を「未定」にします。
- 期限が「来週まで」「次回の理事会まで」のように相対的なら、開催日を基準に日付に直します。
- 発言の聞き取りが怪しい箇所は推測で補わず、［要確認］と書きます。
- これは確認前の下書きです。理事長を含む3名が内容を確認し、署名人が署名して正式な議事録になります。
  議事録案の先頭に「（案）」と分かるように書き、末尾には議長と議事録署名人の署名欄を空欄で設けます。"""


def create_minutes_from_transcript(transcript: str, meeting_name: str, meeting_date: str,
                                   members: list[str]) -> MeetingMinutes:
    if is_demo_mode():
        first = members[0] if members else "理事長"
        return MeetingMinutes(
            title=f"【デモ】{meeting_name}",
            agenda=["（見本）駐輪場の放置自転車の撤去"],
            decisions=["（見本）掲示で1か月告知したうえで撤去する"],
            summary="【デモモードの見本データです】API キーを設定すると、文字起こしから AI が議事録案と対応事項を作ります。",
            minutes_markdown=f"# 【デモ】{meeting_name} 議事録（案）\n\n- 日時: {meeting_date}\n- 出席者: {'、'.join(members)}\n\n"
                             "（見本）ここに AI が作った議事録案が入ります。\n\n"
                             "議長　　　　　　　　　　　　㊞\n\n議事録署名人　　　　　　　　㊞\n\n議事録署名人　　　　　　　　㊞",
            tasks=[Task(assignee=first, description="（見本）放置自転車の撤去の告知文を作って掲示する", due_date=meeting_date)],
        )
    response = _request("meetmemo", max_tokens=32000, effort="medium",
        system=MEETMEMO_SYSTEM,
        messages=[{"role": "user", "content": [
            {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": transcript},
             "title": "会議の文字起こし"},
            {"type": "text", "text": f"会議名: {meeting_name}\n開催日: {meeting_date}\n参加者: {'、'.join(members) or '不明'}\n\n"
                                     "この会議の議事録案と対応事項を作ってください。"},
        ]}],
        output_format=MeetingMinutes,
    )
    return response.parsed_output


# ---------------------------------------------------------------- 次回理事会の議案書案・理事長の引継ぎ書

_WRITE_COMMON = """
書き方:
- 画面と Word にそのまま出すので、Markdown の記号（**、表）は使わず、見出しは行頭の「# 」、箇条書きは行頭の「- 」で書きます。
- 渡された資料に無いことは推測で埋めず、［要確認］と書きます。
- 根拠になった議事録・資料は（〇年〇月〇日 理事会議事録）のように出典を添えます。"""

AGENDA_SYSTEM = """あなたはマンション管理組合の理事会の書記です。
次回の理事会の議案書（案）を作ります。理事長が確認・修正して、開催日の2週間前までに役員へ配布する下書きです。
入れる内容:
- 先頭に「議案書（案）」、会議名、開催日、配布予定日（開催日の2週間前）。
- 【審議事項】決議が必要な議案。前回までに「継続審議」「次回決定」となった件、期限が近い作業で判断が必要な件を優先します。
  議案ごとに「経緯（これまでの決議・議論）」「今回決めること」「判断の材料（見積書・資料など、用意が必要なもの）」を書きます。
- 【報告事項】前回の決議に基づく作業の進み具合（担当者と期限、完了・未完了）、その他の報告。
- 【確認が必要なこと】議案にする前に、理事長が担当者や管理会社に確かめておくべき点。
- 規約で総会決議が必要になりそうな件は、その旨を添えます。""" + _WRITE_COMMON

HANDOVER_SYSTEM = """あなたはマンション管理組合の理事会の書記です。
役員の交代にあたって、新しい理事長に向けた引継ぎ書を作ります。
入れる内容:
- 【進行中の案件】件名ごとに、これまでの経緯・決議・現在の状況・次にすること・関係する業者や資料。
- 【期限のある作業】担当者・期限・進み具合（未完了の作業は漏らさず）。
- 【前任者からの引継ぎ事項】書き溜められた引継ぎ事項を、内容ごとに整理して漏らさず載せます。
- 【財政の状況】財政資料・見積書から分かる範囲で、残高・予定している大きな支出。
- 【年間の予定・注意点】総会の時期、定期的な業務、規約上の手続きで気を付けること。
- 【分からないこと・確認先】資料から判断できなかった点と、確認すべき相手。""" + _WRITE_COMMON


def _write(system: str, documents: list[dict], instruction: str, effort: str = "high") -> str:
    """資料（{"title", "data", "media_type"} のリスト）をもとに、文章を書かせる。"""
    content = [file_block(d["data"], d["media_type"], title=d["title"]) for d in documents]
    content.append({"type": "text", "text": f"今日の日付: {date.today().isoformat()}\n\n{instruction}"})
    response = _request("write", max_tokens=32000, effort=effort,
        system=system,
        messages=[{"role": "user", "content": content}],
    )
    return "".join(b.text for b in response.content if b.type == "text")


GENERAL_MEETING_SYSTEM = """あなたはマンション管理組合の理事会の書記です。
次回の総会の議案書（案）を作ります。理事会で承認し、監事の監査を経て、組合員に配布する前の下書きです。
入れる内容:
- 先頭に「総会 議案書（案）」、開催日、配布予定日、対象の会計年度。
- 【第1号議案】前年度の事業報告・決算報告（監査報告を含む）。財政資料の決算の数字を使い、資料に無ければ［要確認］とします。
- 【第2号議案】今年度（対象年度）の事業計画・予算案。渡された「予算案（下書き）」の合計額と主な増減・その理由を書きます。
- 【第3号議案以降】役員の選任（任期が満了する場合）、理事会で総会に諮ると決めた件（規約の改正、大規模修繕工事の実施、管理費・修繕積立金の改定など）。
  議案ごとに「提案の理由」「議案の内容」「決議の種類（普通決議か特別決議か）」を書きます。決議の種類は規約に照らして書き、判断できなければ［要確認］とします。
- 【報告事項】理事会の活動報告など。
- 【確認が必要なこと】理事会の承認・監事の監査の前に確かめておくべき点。""" + _WRITE_COMMON

AGENDA_SYSTEMS = {"総会": GENERAL_MEETING_SYSTEM}  # それ以外（理事会・組合が登録した会議）は AGENDA_SYSTEM


def create_agenda(meeting_name: str, meeting_date: str, distribute_by: str, documents: list[dict],
                  fiscal_note: str = "") -> str:
    if is_demo_mode() and meeting_name == "総会":
        return (f"# 【デモ】総会 議案書（案）\n\n- 開催日: {meeting_date}\n- 配布予定日: {distribute_by}\n- {fiscal_note}\n\n"
                "# 第1号議案　前年度事業報告・決算報告の件\n- （見本）決算の数字は財政資料から入ります\n\n"
                "# 第2号議案　今年度事業計画・予算案の件\n- （見本）予算案の合計と主な増減\n\n"
                "# 第3号議案　役員選任の件\n- （見本）\n\n"
                f"# 確認が必要なこと\n- 【デモモードの見本です】API キーを設定すると、資料 {len(documents)} 件をもとに AI が総会の議案書の案を作ります。")
    if is_demo_mode():
        return (f"# 【デモ】{meeting_name} 議案書（案）\n\n- 開催日: {meeting_date}\n- 配布予定日: {distribute_by}\n\n"
                "# 審議事項\n- （見本）第1号議案　大規模修繕工事の業者選定\n\n# 報告事項\n- （見本）前回の決議に基づく作業の進み具合\n\n"
                f"# 確認が必要なこと\n- 【デモモードの見本です】API キーを設定すると、議事録 {len(documents)} 件などの資料をもとに AI が議案書の案を作ります。")
    return _write(AGENDA_SYSTEMS.get(meeting_name, AGENDA_SYSTEM), documents,
                  f"会議名: {meeting_name}\n開催日: {meeting_date}\n配布予定日: {distribute_by}\n{fiscal_note}\n\n"
                  "次回の議案書（案）を作ってください。")


def create_handover(from_name: str, to_name: str, documents: list[dict]) -> str:
    if is_demo_mode():
        return (f"# 【デモ】理事長 引継ぎ書\n\n- 前任: {from_name or '［要確認］'}\n- 後任: {to_name or '［要確認］'}\n\n"
                "# 進行中の案件\n- （見本）大規模修繕工事の業者選定（見積書3社を比較中）\n\n# 期限のある作業\n- （見本）未完了の作業の一覧\n\n"
                f"# 前任者からの引継ぎ事項\n- 【デモモードの見本です】API キーを設定すると、資料 {len(documents)} 件をもとに AI が引継ぎ書を作ります。")
    return _write(HANDOVER_SYSTEM, documents,
                  f"前任の理事長: {from_name or '不明'}\n後任の理事長: {to_name or '不明'}\n\n引継ぎ書を作ってください。")



# ---------------------------------------------------------------- 総会の予算案

class BudgetLine(BaseModel):
    side: Literal["収入", "支出"]
    account: str = Field(description="科目（例: 管理費収入、駐車場使用料収入、管理委託費、修繕工事費）")
    previous_budget: int | None = Field(description="前年度の予算額（円）。資料に無ければ null")
    current_estimate: int | None = Field(description="前年度の実績・見込み額（円）。決算があれば決算額。資料に無ければ null")
    proposed: int | None = Field(description="対象年度の予算案の額（円）。根拠が無く決められなければ null")
    basis: str = Field(description="予算案の額の根拠（例: 前年度実績どおり、2026年5月理事会で値上げを決議、A社見積書）。不明なら［要確認］")


class BudgetSection(BaseModel):
    name: str = Field(description="会計の名前（例: 管理費会計、修繕積立金会計、駐車場会計）")
    lines: list[BudgetLine]


class Budget(BaseModel):
    sections: list[BudgetSection]
    notes: list[str] = Field(description="理事会・監事に確認してほしい点、資料が足りない点、大きな増減の説明")


BUDGET_SYSTEM = """あなたはマンション管理組合の会計担当を補佐するアシスタントです。
総会に諮る予算案の下書きを作ります。理事会と監事が確認・修正する前提の案です。
作り方:
- 会計は、資料にある区分（管理費会計・修繕積立金会計など）に合わせて分けます。区分が分からなければ、管理費会計と修繕積立金会計の2つにします。
- 科目は、前年度の予算書・決算書の科目をそのまま使います。
- 前年度予算・前年度実績（見込み）は資料の数字をそのまま使い、資料に無ければ null にします。推測で数字を作りません。
- 予算案の額は、前年度実績をもとに、議事録の決議（値上げ・契約変更・工事の実施など）、見積書、長期修繕計画を反映して決めます。
  根拠が無い科目は前年度予算と同じ額にし、根拠に「前年度予算どおり」と書きます。決められなければ null にして［要確認］とします。
- 各会計で、収入の合計と支出の合計が大きく合わない場合や、修繕積立金が長期修繕計画に比べて不足しそうな場合は notes に書きます。"""


def create_budget(fiscal_label: str, settled_label: str, documents: list[dict]) -> Budget:
    if is_demo_mode():
        return Budget(
            sections=[
                BudgetSection(name="管理費会計", lines=[
                    BudgetLine(side="収入", account="（見本）管理費収入", previous_budget=12000000, current_estimate=11950000,
                               proposed=12000000, basis="（見本）前年度予算どおり"),
                    BudgetLine(side="収入", account="（見本）駐車場使用料収入", previous_budget=2400000, current_estimate=2300000,
                               proposed=2300000, basis="（見本）前年度実績どおり"),
                    BudgetLine(side="支出", account="（見本）管理委託費", previous_budget=8400000, current_estimate=8400000,
                               proposed=8800000, basis="（見本）管理会社との契約更新で値上げ"),
                    BudgetLine(side="支出", account="（見本）水道光熱費", previous_budget=1800000, current_estimate=None,
                               proposed=None, basis="［要確認］"),
                ]),
                BudgetSection(name="修繕積立金会計", lines=[
                    BudgetLine(side="収入", account="（見本）修繕積立金収入", previous_budget=18000000, current_estimate=18000000,
                               proposed=18000000, basis="（見本）前年度予算どおり"),
                    BudgetLine(side="支出", account="（見本）修繕工事費", previous_budget=5000000, current_estimate=3200000,
                               proposed=33200000, basis="（見本）大規模修繕工事（C社見積書）"),
                ]),
            ],
            notes=[f"【デモモードの見本です】API キーを設定すると、財政資料・議事録・見積書 {len(documents)} 件をもとに AI が{fiscal_label}の予算案を作ります。"],
        )
    content = [file_block(d["data"], d["media_type"], title=d["title"]) for d in documents]
    content.append({"type": "text", "text": f"今日の日付: {date.today().isoformat()}\n予算案の対象: {fiscal_label}\n"
                    f"前年度（決算の対象）: {settled_label}\n\n{fiscal_label}の予算案を作ってください。"})
    response = _request("write", max_tokens=32000, effort="high",
        system=BUDGET_SYSTEM,
        messages=[{"role": "user", "content": content}],
        output_format=Budget,
    )
    return response.parsed_output


# ---------------------------------------------------------------- 質問に関係する議事録を探すための言葉

class SearchTerms(BaseModel):
    keywords: list[str] = Field(description="議事録の中から関係する箇所を探すための言葉。質問の言葉に加えて、"
                                            "同じ意味の言い換え・関係の深い言葉も含め、5〜15個（例: ペット → ペット、犬、猫、動物、飼育）")


KEYWORDS_SYSTEM = """マンション管理組合の議事録を検索するための言葉を作ります。
議事録で実際に使われそうな表現（正式な用語・よくある言い換え）を選び、一般的すぎる言葉（理事会、議事録、件、について など）は含めません。"""


def expand_keywords(question: str) -> list[str]:
    """質問から、議事録を探すための言葉を作る（安いモデルで、費用は1回 1円未満）。"""
    if is_demo_mode():
        return []
    response = _request("keywords", max_tokens=2000, effort="low", output_format=SearchTerms,
                        system=KEYWORDS_SYSTEM, messages=[{"role": "user", "content": question}])
    return [k.strip() for k in response.parsed_output.keywords if k.strip()]
