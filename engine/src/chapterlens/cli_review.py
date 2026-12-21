"""CLI(review。CH7): 採点表を作る / 採点を集計する / 切り抜きに使われた所との重なりを出す。cli.py から登録される。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .captions import parse_captions
from .chatlog import check_video_id
from .cli_tools import _load
from .clipmatch import coverage, locate
from .digest import select_digest, total_seconds
from .export import ExportError
from .review import build_items, matched_spans, render_html, sample_spans, score

SCHEMA = "chapterlens/review@1"
TARGET_MIN = 15.0
PER_METHOD = 20  # 採点する区間の数(方法ごと)


def _error(message: str) -> int:
    print(f"エラー: {message}", file=sys.stderr)
    return 1


def _json(path: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"形が違います: {path}")
    return data


def _percent(value: float | None) -> str:
    return "-" if value is None else f"{value:.0%}"


def _cmd_make(args: argparse.Namespace) -> int:
    video_id = check_video_id(args.video_id)
    if args.target_minutes <= 0:
        return _error("--target-minutes は正の数です")
    cues, bounds, duration = _load(args.captions, args.duration, None)
    target = args.target_minutes * 60
    ch4 = select_digest(cues, bounds, duration, ratio=min(1.0, target / duration))
    if not ch4:
        return _error("字幕からダイジェストの区間を作れません(短すぎる・言葉が少ない)")
    methods = {"ch4": ch4, "random": matched_spans(ch4, duration, seed=video_id)}
    if args.per_method < 1:
        return _error("--per-method は 1 以上です")
    sample = {k: sample_spans(v, args.per_method, seed=f"{video_id}:{k}") for k, v in methods.items()}
    items = build_items(sample)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    doc = {"schema": SCHEMA, "video_id": video_id, "target_s": target, "duration_s": duration, "methods": methods, "sample": sample, "items": items}
    (out / f"{video_id}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / f"{video_id}.html").write_text(render_html(video_id, items), encoding="utf-8")
    minutes = sum(i["end_s"] - i["start_s"] for i in items) / 60
    print(f"{out / (video_id + '.html')} を作りました({len(items)} 項目・合計 {minutes:.0f} 分・ダイジェスト {total_seconds(methods['ch4']) / 60:.1f} 分)")
    return 0


def _cmd_score(args: argparse.Namespace) -> int:
    sheet, result = _json(args.sheet), _json(args.answers)
    if result.get("video_id") != sheet["video_id"]:
        return _error("別の動画の採点結果です")
    ids = {i["id"] for i in sheet["items"]}
    answers = {k: v for k, v in result["answers"].items() if k in ids}
    print(f"{sheet['video_id']}: 採点 {len(answers)} / {len(ids)}")
    print("| 方法 | 当たり率 | 採点した分 / 全体(分) |")
    print("|---|---|---|")
    for name, row in score(sheet.get("sample", sheet["methods"]), sheet["items"], answers).items():
        print(f"| {name} | {_percent(row['precision'])} | {row['rated_s'] / 60:.1f} / {row['total_s'] / 60:.1f} |")
    return 0


def _cmd_clips(args: argparse.Namespace) -> int:
    sheet = _json(args.review)
    stream = parse_captions(args.stream)
    found: list[dict] = []
    for path in args.clips:
        part = locate(stream, parse_captions(path))
        name = Path(path).name
        if not part:
            print(f"{name}: 見つかりません(別の配信か、字幕が違いすぎる)")
            continue
        for f in part:
            print(f"{name}: https://youtu.be/{sheet['video_id']}?t={int(f['start_s'])}(似ている度合い {f['score']:.2f})")
        found += part
    if not found:
        return _error("どの切り抜きも、配信の中に見つかりません")
    print("| 方法 | 収録率 |")
    print("|---|---|")
    for name, spans in sheet["methods"].items():
        print(f"| {name} | {_percent(coverage(found, spans))} |")
    return 0


def _run(args: argparse.Namespace) -> int:
    try:
        return args.review_func(args)
    except FileNotFoundError as e:
        return _error(f"ファイルがありません: {e.filename}")
    except KeyError as e:
        return _error(f"ファイルの形が違います(項目がありません: {e})")
    except (ExportError, OSError, ValueError, TypeError, AttributeError) as e:
        return _error(str(e))


def register(sub) -> None:
    review = sub.add_parser("review", help="ダイジェストの当たり率を測る(採点表・集計・切り抜きとの重なり)")
    rs = review.add_subparsers(dest="review_command", required=True)

    m = rs.add_parser("make", help="字幕から、方法を伏せた採点表(HTML)を作る")
    m.add_argument("captions", help="配信の字幕(.vtt / .srt / .json3)")
    m.add_argument("--video-id", required=True)
    m.add_argument("--target-minutes", type=float, default=TARGET_MIN, help="ダイジェストの目標の長さ(分)")
    m.add_argument("--per-method", type=int, default=PER_METHOD, help="採点に出す区間の数(方法ごと)")
    m.add_argument("--duration", type=float, help="動画の長さ(秒)。省略すると字幕の終わり")
    m.add_argument("--out", required=True, help="書き出し先のフォルダ")
    m.set_defaults(func=_run, review_func=_cmd_make)

    s = rs.add_parser("score", help="採点の結果から、方法ごとの当たり率を出す")
    s.add_argument("sheet", help="make が作った <動画ID>.json")
    s.add_argument("answers", help="採点表で保存した結果(JSON)")
    s.set_defaults(func=_run, review_func=_cmd_score)

    c = rs.add_parser("clips", help="切り抜きに使われた所を配信の中で探し、区間がどれだけ拾えたかを出す")
    c.add_argument("stream", help="配信の字幕")
    c.add_argument("clips", nargs="+", help="切り抜きの字幕")
    c.add_argument("--review", required=True, help="make が作った <動画ID>.json")
    c.set_defaults(func=_run, review_func=_cmd_clips)
