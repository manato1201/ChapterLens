"""ダイジェストの基準を測る(CH7): 比べる区間を作り、方法を伏せた採点表(HTML 1 枚)にして、当たり率を出す。"""

from __future__ import annotations

import html
import json
import random

from .chatlog import check_video_id
from .digest import _merge


def matched_spans(reference: list[dict], duration_s: float, seed) -> list[dict]:
    """比べる相手: reference と同じ長さの区間(順番は混ぜる)を、字幕を見ずに全体へ散らす。

    長さと合計がそろうので、採点する人が見分けられず、収録率も長さの差で有利にならない。
    """
    lengths = [s["end_s"] - s["start_s"] for s in reference]
    if not lengths or duration_s <= 0:
        return []
    rng = random.Random(seed)
    rng.shuffle(lengths)
    free = max(0.0, duration_s - sum(lengths))
    weights = [rng.uniform(0.2, 1.8) for _ in range(len(lengths) + 1)]
    out, pos = [], 0.0
    for length, weight in zip(lengths, weights):
        pos += free * weight / sum(weights)
        start = round(pos, 3)
        out.append({"start_s": start, "end_s": round(min(duration_s, start + length), 3)})
        pos += length
    return out


def build_items(methods: dict[str, list[dict]]) -> list[dict]:
    """方法ごとの区間をまとめて、重なりを 1 項目にした採点の単位(時刻順)。ID は時刻から作る。"""
    merged = _merge([(s["start_s"], s["end_s"]) for spans in methods.values() for s in spans])
    return [{"id": f"{int(a)}-{int(b)}", "start_s": a, "end_s": b} for a, b in merged]


def _overlap(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> float:
    return sum(max(0.0, min(x1, y1) - max(x0, y0)) for x0, x1 in a for y0, y1 in b)


def score(methods: dict[str, list[dict]], items: list[dict], answers: dict[str, bool]) -> dict:
    """方法ごとの当たり率 = 「価値あり」と重なる秒 ÷ 採点した項目と重なる秒。未採点は数えない。"""
    rated = [(i["start_s"], i["end_s"]) for i in items if i["id"] in answers]
    good = [(i["start_s"], i["end_s"]) for i in items if answers.get(i["id"]) is True]
    out = {}
    for name, spans in methods.items():
        own = _merge([(s["start_s"], s["end_s"]) for s in spans])
        rated_s = _overlap(own, rated)
        out[name] = {
            "precision": round(_overlap(own, good) / rated_s, 4) if rated_s else None,
            "rated_s": round(rated_s, 3),
            "total_s": round(sum(b - a for a, b in own), 3),
        }
    return out


def hms(seconds: float) -> str:
    """秒を H:MM:SS にする。"""
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


_PAGE = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>採点 __ID__</title>
<style>
body{font-family:system-ui,sans-serif;max-width:46rem;margin:0 auto;padding:1rem;line-height:1.6}
li{display:flex;gap:1rem;flex-wrap:wrap;align-items:center;padding:.4rem 0;border-bottom:1px solid #ccc}
ol{padding:0;list-style:none}label{cursor:pointer}textarea{width:100%;height:6rem}
</style></head><body>
<h1>採点 __ID__</h1>
<p>リンクから区間の始まりを開き、終わりの時刻まで見て、「ダイジェストに入れる価値があるか」を選ぶ。分からないものは、選ばなくてよい(数えない)。選んだ内容は、このブラウザに残る。</p>
<p id="count" aria-live="polite"></p>
<ol>__ROWS__</ol>
<p><button id="save">結果を保存(ファイル)</button> <button id="copy">結果をコピー</button></p>
<textarea id="out" readonly aria-label="結果の JSON"></textarea>
<script>
const VIDEO = __VIDEO__, KEY = "cl-review-" + VIDEO;
let answers = {};
try { answers = JSON.parse(localStorage.getItem(KEY)) || {}; } catch (e) {}
const inputs = [...document.querySelectorAll("input[type=radio]")];
const json = () => JSON.stringify({ video_id: VIDEO, answers });
function refresh() {
  const ids = new Set(inputs.map((i) => i.name));
  document.getElementById("count").textContent = "採点 " + Object.keys(answers).filter((k) => ids.has(k)).length + " / " + ids.size;
  document.getElementById("out").value = json();
}
for (const input of inputs) {
  if (answers[input.name] === (input.value === "1")) input.checked = true;
  input.addEventListener("change", () => {
    answers[input.name] = input.value === "1";
    try { localStorage.setItem(KEY, JSON.stringify(answers)); } catch (e) {}
    refresh();
  });
}
document.getElementById("save").addEventListener("click", () => {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([json()], { type: "application/json" }));
  a.download = VIDEO + ".answers.json";
  a.click();
  URL.revokeObjectURL(a.href);
});
document.getElementById("copy").addEventListener("click", () => {
  const out = document.getElementById("out");
  out.select();
  navigator.clipboard?.writeText(out.value).catch(() => {});
});
refresh();
</script>
</body></html>
"""


def render_html(video_id: str, items: list[dict]) -> str:
    """方法の名前を書かない採点表。外部の読み込みはしない。"""
    check_video_id(video_id)
    rows = []
    for item in items:
        start, end, name = int(item["start_s"]), item["end_s"], html.escape(item["id"])
        rows.append(
            f'<li><a href="https://youtu.be/{video_id}?t={start}" target="clplayer">{hms(start)} 〜 {hms(end)}</a>'
            f"<span>約 {round(end - item['start_s'])} 秒</span>"
            f'<label><input type="radio" name="{name}" value="1"> 価値あり</label>'
            f'<label><input type="radio" name="{name}" value="0"> なし</label></li>'
        )
    return _PAGE.replace("__ID__", video_id).replace("__VIDEO__", json.dumps(video_id)).replace("__ROWS__", "\n".join(rows))
