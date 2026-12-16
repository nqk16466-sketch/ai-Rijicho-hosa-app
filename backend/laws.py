"""アプリに最初から組み込んだ法律（区分所有法・マンション管理適正化法）。

e-Gov 法令検索から取り寄せ、条ごとに分けて backend/laws/*.json に持っている（作り方は tools/build_laws.py）。
2つで約11万文字あり、毎回全部を渡すと費用が大きく増えるため、質問に関係する条だけを AI に渡す。
"""

import json
import math
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "laws"
LAW_IDS = ["kubun", "tekiseika"]
# 1つの法律から AI に渡す抜粋の上限（文字数）。目次は別に付ける
EXCERPT_CHARS = 12_000
# いちばん当たった条の、この割合より低い条は渡さない（関係の薄い条で枠を埋めないため）
MIN_RATIO = 0.3


@lru_cache(maxsize=None)
def load(law_id: str) -> dict:
    return json.loads((DATA_DIR / f"{law_id}.json").read_text(encoding="utf-8"))


def info(law_id: str) -> dict:
    d = load(law_id)
    return {"id": law_id, "name": d["name"], "title": d["title"], "version": d["version"], "page": d["page"]}


def excerpt_all(terms: list[str]) -> list[tuple[str, str, list[str]]]:
    """質問に関係する条の抜粋を、法律ごとに作る。戻り値は［（法律の ID, AI に渡す文章, 使った条の見出し）］。

    2つの法律をまとめて点数をつけ、いちばん当たった条に比べて低い条は渡さない。
    「変更」だけが当たる適正化法の届出の条のように、関係の薄い条で枠を埋めないため。
    """
    all_chunks = [(law_id, c) for law_id in LAW_IDS for c in load(law_id)["chunks"]]
    n = len(all_chunks)
    # 多くの条に出てくる言葉（「変更」「区分所有者」など）ほど軽く数える
    weight = {t: math.log((n + 1) / (1 + sum(t in c["text"] for _, c in all_chunks))) for t in terms}

    def score(c: dict) -> float:
        return sum(weight[t] * (5 * c["label"].count(t) + min(c["text"].count(t), 10)) for t in terms)

    # 言葉が2つ以上あるときは、2つ以上当たった条だけにする（「変更」だけ当たる届出の条などを外す）
    found = [t for t in terms if weight[t] < math.log(n + 1)]  # どこかの条に出てくる言葉
    need = min(2, len(found))

    def hits(c: dict) -> int:
        return sum(t in c["text"] or t in c["label"] for t in found)

    if need == 2 and not any(hits(c) >= 2 for _, c in all_chunks):
        need = 1
    scores = {id(c): score(c) if hits(c) >= need else 0 for _, c in all_chunks}
    top = max(scores.values(), default=0)
    if top <= 0:
        return []
    results = []
    for law_id in LAW_IDS:
        d = load(law_id)
        chunks = d["chunks"]
        ranked = sorted((c for c in chunks if scores[id(c)] >= top * MIN_RATIO), key=lambda c: -scores[id(c)])
        picked, chars = [], 0
        for c in ranked:
            if chars + len(c["text"]) > EXCERPT_CHARS:
                continue
            picked.append(c)
            chars += len(c["text"])
        if not picked:
            continue
        picked.sort(key=chunks.index)  # 法律の条の順に並べる
        head = (f'{d["title"]}（{d["law_num"]}）　{d["version"]}\n出典：{d["source"]} {d["page"]}\n'
                "※ 下は質問に関係しそうな条の抜粋です（附則は含みません）。\n\n"
                "【目次（章・条の見出し）】\n" + "\n".join(d["index"]) + "\n\n【抜粋】\n")
        body = "\n\n".join(f'■ {c["label"]}（{c["chapter"]}）\n{c["text"]}' for c in picked)
        results.append((law_id, head + body, [c["label"] for c in picked]))
    return results
