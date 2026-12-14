"""質問に関係する議事録を選ぶ。

議事録が数百〜数千件になると、全部を AI に渡すと上限（100万トークン）を超え、費用もかさむ。
そこで、質問から探す言葉を作り、言葉がよく出てくる議事録を選んで、その本文だけを渡す。
（AI に渡す量がほぼ一定になるので、件数が増えても1回の費用はほとんど変わらない）
"""

import re

from . import ai, store

# 本文をそのまま渡す議事録の上限（件数と文字数）。残りは決定事項だけを渡す
FULL_TEXT_LIMIT = 20
FULL_TEXT_CHARS = 120_000
DECISIONS_LIMIT = 100

# 漢字・カタカナ・英数字が2文字以上続くところを、探す言葉として使う（AI を使わない最低限の方法）
_TERM = re.compile(r"[一-龥々〆ヵヶ]{2,}|[ァ-ヴー]{2,}|[A-Za-z0-9]{2,}")
_STOP = {"理事会", "議事録", "総会", "について", "どのよう", "ですか", "ません", "過去", "以前", "現在", "今後"}


def search_terms(question: str) -> list[str]:
    terms = [t for t in _TERM.findall(question) if t not in _STOP]
    try:
        terms += ai.expand_keywords(question)
    except Exception:  # noqa: BLE001  言葉の追加に失敗しても、質問の言葉だけで探せばよい
        pass
    return list(dict.fromkeys(terms))  # 重複を除く（順番は保つ）


def _score(doc: dict, terms: list[str]) -> float:
    head = " ".join([doc["title"], doc["summary"], *doc["agenda"], *doc["decisions"]])
    body = doc["full_text"]
    score = 0.0
    for t in terms:
        score += 3 * head.count(t) + min(body.count(t), 10)
    return score


def select_minutes(question: str) -> dict:
    """関係しそうな議事録を選ぶ。戻り値: full（本文を渡す）、decisions（決定事項だけ渡す）、total、terms。"""
    minutes = store.all_minutes()
    terms = search_terms(question)
    scored = sorted(((_score(m, terms), m) for m in minutes), key=lambda x: (x[0], x[1]["meeting_date"]), reverse=True)
    hits = [m for s, m in scored if s > 0]
    if not hits:  # 言葉が見つからないときは、新しい議事録から
        hits = sorted(minutes, key=lambda m: (m["meeting_date"], m["id"]), reverse=True)
    full, chars = [], 0
    for m in hits:
        if len(full) >= FULL_TEXT_LIMIT or chars + len(m["full_text"]) > FULL_TEXT_CHARS:
            break
        full.append(m)
        chars += len(m["full_text"])
    rest = [m for m in hits[len(full):] if m["decisions"]][:DECISIONS_LIMIT]
    by_date = lambda ms: sorted(ms, key=lambda m: (m["meeting_date"] or "9999", m["id"]))  # noqa: E731
    return {"full": by_date(full), "decisions": by_date(rest), "total": len(minutes), "terms": terms}
