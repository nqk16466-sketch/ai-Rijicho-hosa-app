"""アプリに最初から組み込んだ「マンション標準管理規約」（国土交通省）。

単棟型・団地型・複合用途型の3つを、条文とコメントに分けて backend/standard_rules/*.json に持っている
（作り方は tools/build_standard_rules.py）。組合の設定で選んだ型から、質問に関係する条だけを AI に渡す。
1つの型は約11〜13万文字あり、毎回全部を渡すと1回の費用が大きく増えるため。
"""

import json
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "standard_rules"
TYPES = {"single": "単棟型", "complex": "団地型", "mixed": "複合用途型"}
DEFAULT_TYPE = "single"
# AI に渡す抜粋の上限（文字数）。目次は別に付ける
EXCERPT_CHARS = 30_000


@lru_cache(maxsize=None)
def load(type_id: str) -> dict:
    return json.loads((DATA_DIR / f"{type_id}.json").read_text(encoding="utf-8"))


def info(type_id: str) -> dict:
    """画面に出す、型の名前と版。"""
    d = load(type_id)
    return {"type": type_id, "name": d["name"], "title": d["title"], "version": d["version"], "page": d["page"]}


def _score(chunk: dict, terms: list[str]) -> float:
    return sum(5 * chunk["label"].count(t) + min(chunk["text"].count(t), 10) for t in terms)


def excerpt(type_id: str, terms: list[str]) -> tuple[str, list[str]]:
    """質問に関係する条文とコメントの抜粋を作る。戻り値は（AI に渡す文章, 使った条の見出し）。

    よく当たる条から順に、その条の本文とコメントを組にして加える（本文だけ・コメントだけにならないように）。
    """
    d = load(type_id if type_id in TYPES else DEFAULT_TYPE)
    chunks = d["chunks"]
    ranked = sorted((c for c in chunks if _score(c, terms) > 0), key=lambda c: -_score(c, terms))
    picked: list[dict] = []
    chars = 0
    for c in ranked:
        # 同じ条の本文とコメントをまとめて加える
        group = [x for x in chunks if x is c or (c["articles"] and set(x["articles"]) & set(c["articles"]))]
        group = [x for x in group if x not in picked]
        size = sum(len(x["text"]) for x in group)
        if chars + size > EXCERPT_CHARS:
            if picked:
                continue
            group, size = [c], len(c["text"])  # 1つ目が大きすぎるときは、当たった部分だけ
        picked += group
        chars += size
    if not picked:  # 言葉が当たらないときは、標準管理規約の考え方（全般関係のコメント）だけ渡す
        picked = [c for c in chunks if c["label"] == "コメント：全般関係"]
    picked.sort(key=chunks.index)  # 規約の順に並べる
    head = (f'{d["title"]}　{d["version"]}\n出典：国土交通省 {d["page"]}\n'
            f"※ 国が示すひな形です。この組合の規約そのものではありません。下は質問に関係しそうな条文とコメントの抜粋です。\n\n"
            "【目次（条の見出し）】\n" + "\n".join(d["index"]) + "\n\n【抜粋】\n")
    body = "\n\n".join(f'■ {c["label"]}\n{c["text"]}' for c in picked)
    used = list(dict.fromkeys(c["label"] for c in picked if c["kind"] == "本文"))
    return head + body, used
