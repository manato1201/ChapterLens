import pytest
from synth import make_video

from chapterlens.digest import select_digest, total_seconds
from chapterlens.review import build_items, matched_spans, render_html, sample_spans, score

VID = "abcDEF12345"


def span(a, b):
    return {"start_s": float(a), "end_s": float(b)}


def test_comparison_spans_look_like_the_digest_spans():
    ch4 = [span(100, 160), span(300, 315), span(900, 1140), span(2000, 2090), span(5000, 5020)]
    other = matched_spans(ch4, 7200, seed=1)
    length = lambda spans: sorted(round(s["end_s"] - s["start_s"], 2) for s in spans)
    assert length(other) == length(ch4)  # 長さでは見分けられない・合計も同じ
    assert all(a["end_s"] <= b["start_s"] for a, b in zip(other, other[1:]))
    assert other[0]["start_s"] >= 0 and other[-1]["end_s"] <= 7200
    assert other[0]["start_s"] < 7200 / 3 and other[-1]["end_s"] > 7200 * 2 / 3  # 全体に散らす
    gaps = [b["start_s"] - a["end_s"] for a, b in zip(other, other[1:])]
    assert max(gaps) - min(gaps) > 60  # 等間隔ではない
    assert other == matched_spans(ch4, 7200, seed=1) != matched_spans(ch4, 7200, seed=2)
    assert matched_spans([span(0, 600)], 600, seed=1) == [span(0, 600)]
    assert matched_spans([], 600, seed=1) == []


def test_overlapping_spans_become_one_item():
    items = build_items(
        {
            "ch4": [span(10, 40), span(100, 130)],
            "uniform": [span(30, 60), span(200, 230)],
        }
    )
    assert [(i["start_s"], i["end_s"]) for i in items] == [
        (10, 60),
        (100, 130),
        (200, 230),
    ]
    assert len({i["id"] for i in items}) == 3


def test_unrated_items_are_excluded_from_precision():
    methods = {"ch4": [span(10, 40), span(100, 130)], "uniform": [span(200, 230)]}
    items = build_items(methods)
    r = score(methods, items, {items[0]["id"]: True})
    assert r["ch4"] == {"precision": 1.0, "rated_s": 30.0, "total_s": 60.0}
    assert r["uniform"] == {"precision": None, "rated_s": 0.0, "total_s": 30.0}
    r = score(
        methods, items, {items[0]["id"]: True, items[1]["id"]: False, "999-1000": True}
    )
    assert r["ch4"]["precision"] == 0.5


def test_html_hides_method_names_and_rejects_odd_video_ids():
    methods = {"ch4": [span(3700, 3730)], "uniform": [span(200, 230)]}
    html = render_html(VID, build_items(methods))
    assert "ch4" not in html and "uniform" not in html
    assert f"https://youtu.be/{VID}?t=3700" in html and "1:01:40" in html
    assert "src=" not in html and "<link" not in html  # 外部の読み込みをしない
    with pytest.raises(ValueError):
        render_html('"><script>x', build_items(methods))


def test_ch4_stays_within_20_percent_of_target_for_long_video():
    cues, ref, duration = make_video(
        [230] * 85, lang="en", seed=5
    )  # 約 5.4 時間・章が予算の枠より多い
    assert duration > 18000
    spans = select_digest(cues, ref, duration, ratio=900 / duration)
    assert 720 <= total_seconds(spans) <= 1080, total_seconds(spans)


def test_sample_keeps_n_spans_in_time_order_and_is_repeatable():
    spans = [span(i * 100, i * 100 + 20) for i in range(50)]
    picked = sample_spans(spans, 20, seed="a")
    assert len(picked) == 20 and picked == sorted(picked, key=lambda s: s["start_s"])
    assert all(p in spans for p in picked)
    assert picked == sample_spans(spans, 20, seed="a") != sample_spans(spans, 20, seed="b")
    assert sample_spans(spans[:5], 20, seed="a") == spans[:5]  # 足りなければ全部


def test_sheet_is_a_budget_choice_with_the_target_minutes():
    items = build_items({"ch4": [span(0, 60), span(300, 360)], "random": [span(1000, 1120)]})
    html = render_html(VID, items)
    assert html.count('type="checkbox"') == len(items) and 'type="radio"' not in html
    assert "目安 2 分" in html  # 全体 240 秒の半分
