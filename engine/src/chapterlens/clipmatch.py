"""切り抜きが、元の配信のどこから作られたかを、字幕の言葉で探す(CH7)。

切り抜きを 30 秒ごとに分けて別々に探す(順番の入れ替えや、一部だけの利用があるため)。
似ている度合いは、語の数のベクトルの余弦。どの場面にも出る言葉(です・ます など)は、配信の中での珍しさ(IDF)で軽くする。
min_score 未満は「見つからない」にする。しきい値は日本語の配信 26 本で測った値: 30 秒の 1 片で、無関係な配信を
「見つかった」とするのは 0.3%、同じ配信で文字の 15% が崩れた場合に正しい場所を見つけるのは 98%
(重みを付けない場合は、しきい値 0.35 で無関係の 23% が通った)。
"""

from __future__ import annotations

import math
from collections import Counter

from .captions import Cue
from .digest import _merge
from .text import term_counts

WINDOW_S = 30.0
MIN_SCORE = 0.25
MIN_TERMS = 5  # これより少ない言葉の部分は、偶然の一致が多いので探さない


def _windows(starts: list[float], counts: list[Counter], window_s: float):
    """字幕の開始時刻ごとにずらした窓。(開始時刻, 入る字幕の番号の範囲)"""
    j = 0
    for i, start in enumerate(starts):
        while j < len(starts) and starts[j] < start + window_s:
            j += 1
        yield start, i, j


def _idf(starts: list[float], counts: list[Counter], window_s: float) -> tuple[dict[str, float], float]:
    """語ごとの重み(配信の窓のうち、何割に出るか)。配信に無い語の重みも返す。"""
    df: Counter = Counter()
    for _, i, j in _windows(starts, counts, window_s):
        df.update(set().union(*counts[i:j]))
    n = len(starts)
    return {t: math.log((n + 1) / (k + 1)) for t, k in df.items()}, math.log(n + 1)


def _best(starts: list[float], counts: list[Counter], query: Counter, window_s: float,
          idf: dict[str, float], unseen: float) -> tuple[float, float]:
    """配信の中で query に最も似た窓の(開始時刻, 似ている度合い)。"""
    weighted = {t: v * idf.get(t, unseen) for t, v in query.items()}
    q_norm = math.sqrt(sum(v * v for v in weighted.values()))
    window: Counter = Counter()
    norm2 = 0.0
    added = 0
    best = (0.0, 0.0)
    for start, i, j in _windows(starts, counts, window_s):
        while added < j:
            for t, c in counts[added].items():
                norm2 += idf[t] ** 2 * (2 * window[t] * c + c * c)
                window[t] += c
            added += 1
        if q_norm and norm2 > 1e-9:
            s = sum(v * window[t] * idf.get(t, 0.0) for t, v in weighted.items() if t in window) / (q_norm * math.sqrt(norm2))
            if s > best[1]:
                best = (start, s)
        for t, c in counts[i].items():
            norm2 -= idf[t] ** 2 * (2 * window[t] * c - c * c)
            window[t] -= c
    return best


def locate(stream: list[Cue], clip: list[Cue], window_s: float = WINDOW_S, min_score: float = MIN_SCORE) -> list[dict]:
    """[{start_s, end_s, score}](切り抜きの中の順)。"""
    if not stream or not clip:
        return []
    ordered = sorted(stream, key=lambda c: c.start_s)
    starts = [c.start_s for c in ordered]
    counts = [term_counts(c.text) for c in ordered]
    idf, unseen = _idf(starts, counts, window_s)
    pieces: dict[int, list[Cue]] = {}
    origin = min(c.start_s for c in clip)
    for cue in clip:
        pieces.setdefault(int((cue.start_s - origin) // window_s), []).append(cue)
    found = []
    for k in sorted(pieces):
        cues = pieces[k]
        query = Counter()
        for c in cues:
            query.update(term_counts(c.text))
        if sum(query.values()) < MIN_TERMS:
            continue
        start, similarity = _best(starts, counts, query, window_s, idf, unseen)
        if similarity < min_score:
            continue
        length = max(c.end_s for c in cues) - min(c.start_s for c in cues)
        found.append({"start_s": start, "end_s": start + min(window_s, length), "score": round(min(1.0, similarity), 3)})
    return found


def coverage(found: list[dict], spans: list[dict]) -> float | None:
    """切り抜きに使われた時間のうち、spans が拾えた割合。見つけた所が無ければ None。"""
    a = _merge([(f["start_s"], f["end_s"]) for f in found])
    total = sum(y - x for x, y in a)
    if not total:
        return None
    b = _merge([(s["start_s"], s["end_s"]) for s in spans])
    inter = sum(max(0.0, min(x1, y1) - max(x0, y0)) for x0, x1 in a for y0, y1 in b)
    return round(inter / total, 4)
