"""CLI(chat): 指定した YouTube チャンネルの配信中に、チャットの件数を 30 秒ごとに数える。cli.py から登録される。

残すのは件数と時刻だけ(本文・投稿者は残さない)。API キーは環境変数から読み、表示・保存しない。
規約の注意: YouTube の開発者ポリシー III.E.4.h(API データから新しい指標を作らない)に当たりうる(engine/README.md)。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .chatlog import BUCKET_S, ChatLog, check_video_id, write_json
from .chatrec import DAILY_LIMIT, MIN_WAIT_S, Quota, Watcher, run
from .review import hms
from .ytapi import YouTube

KEY_ENV_DEFAULT = "CHAPTERLENS_YT_KEY"
MIN_INTERVAL_S = 10.0
TOP_PEAKS = 10
_CHANNEL = re.compile(r"@[\w.\-·]{3,60}|UC[A-Za-z0-9_-]{22}")
_STATE = {"recording": "記録中", "done": "終了", "quota": "1 日の上限で一時停止", "skipped": "記録しない", "error": "失敗"}
_REASON = {"ended": "配信が終わりました", "disabled": "チャットが無効です", "no chat": "チャットがありません",
           "not live": "配信中ではありません", "not found": "動画が見つかりません",
           "upcoming": "配信予定"}


def chat_dir() -> Path:
    from .server import default_home

    return default_home() / "chat"


def video_id_of(text: str) -> str:
    """動画 ID か、YouTube の URL から ID を取り出す。"""
    if text.startswith(("http://", "https://")):
        url = urlsplit(text)
        parts = [p for p in url.path.split("/") if p]
        if "v" in parse_qs(url.query):
            text = parse_qs(url.query)["v"][0]
        elif parts:
            text = parts[-1]
    return check_video_id(text)


def _channels() -> list[str]:
    """見張るチャンネル。一覧が壊れていたら ValueError(黙って上書きしない)。"""
    path = chat_dir() / "channels.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError:
        data = None
    if not isinstance(data, list) or not all(isinstance(c, str) for c in data):
        raise ValueError(f"チャンネルの一覧が壊れています。直すか消してください: {path}")
    return data


def _error(message: str) -> int:
    print(f"エラー: {message}", file=sys.stderr)
    return 1


def _cmd_edit(args: argparse.Namespace) -> int:
    try:
        channels = _channels()
    except (OSError, ValueError) as e:
        return _error(str(e))
    if args.chat_command == "list":
        for c in channels:
            print(c)
        return 0
    name = args.channel
    if args.chat_command == "add":
        if not _CHANNEL.fullmatch(name):
            return _error("チャンネルは @ハンドル か、UC で始まる 24 文字の ID で指定します")
        if name not in channels:
            channels.append(name)
    elif name in channels:
        channels.remove(name)
    else:
        return _error(f"登録されていません: {name}")
    write_json(chat_dir() / "channels.json", channels)
    return 0


def _printer():
    """状態が変わったときだけ、1 行ずつ出す。"""
    seen: dict[tuple[str, str], tuple[str, str]] = {}

    def show(watcher: Watcher) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        for row in watcher.status():
            key, value = (row["video_id"], row["channel"]), (row["state"], row["reason"])
            if seen.get(key) != value:
                seen[key] = value
                reason = _REASON.get(row["reason"], row["reason"])
                print(f"{now} {row['video_id'] or row['channel']} {_STATE[row['state']]}" + (f"({reason})" if reason else ""), flush=True)

    return show


def _cmd_record(args: argparse.Namespace) -> int:
    key = os.environ.get(args.key_env, "").strip()
    single = args.chat_command == "record"
    try:
        videos = [video_id_of(args.video)] if single else []
        channels = [] if single else _channels()
    except (OSError, ValueError) as e:
        return _error(str(e))
    interval = args.interval if single else MIN_WAIT_S
    if interval < MIN_INTERVAL_S:
        return _error(f"--interval は {MIN_INTERVAL_S:.0f} 秒以上です")
    if not single and not channels:
        return _error("チャンネルがありません。`chapterlens chat add @ハンドル` で登録してください")
    if not key:
        return _error(f"環境変数 {args.key_env} に、YouTube Data API のキーを入れてください")
    root = Path(args.out) if single and args.out else chat_dir()
    quota = Quota(chat_dir(), args.limit)
    watcher = Watcher(YouTube(key), root, channels, quota, videos=videos, min_wait_s=interval)
    print(f"記録を始めます(Ctrl+C で終了)。保存先 {root} / 今日の使用量 {quota.used(datetime.now(timezone.utc))} / {args.limit}", flush=True)
    run(watcher, on_tick=_printer())
    print(f"終了しました。今日の使用量 {quota.used(datetime.now(timezone.utc))} / {args.limit}")
    return 1 if single and not watcher.sessions else 0


def _cmd_show(args: argparse.Namespace) -> int:
    try:
        video_id = video_id_of(args.video)
        log = ChatLog.load((Path(args.out) if args.out else chat_dir()) / f"{video_id}.json")
    except FileNotFoundError:
        return _error("この動画の記録がありません")
    except (OSError, ValueError) as e:
        return _error(str(e))
    counts = log.counts()
    total = sum(c or 0 for c in counts)
    print(f"{video_id}: {total} 件" + ("" if log.complete else "(途中までの記録)"))
    print(f"件数の多い {BUCKET_S} 秒(時刻は配信の開始から。アーカイブの先頭が切られていると、ずれます)")
    peaks = sorted((i for i, c in enumerate(counts) if c), key=lambda i: (-counts[i], i))[:TOP_PEAKS]
    for i in peaks:
        sec = i * BUCKET_S
        print(f"{hms(sec)}  {counts[i]} 件  https://youtu.be/{video_id}?t={sec}")
    if log.gaps:
        print("記録なし(0 件ではありません): " + "、".join(f"{hms(a)}〜{hms(b)}" for a, b in log.gaps))
    return 0


def register(sub) -> None:
    chat = sub.add_parser("chat", help="配信中のチャット件数を記録する(件数と時刻だけ。YouTube Data API のキーが必要)")
    cs = chat.add_subparsers(dest="chat_command", required=True)
    for name, h in (("add", "見張るチャンネルを足す"), ("remove", "見張るチャンネルを外す")):
        p = cs.add_parser(name, help=h)
        p.add_argument("channel", help="@ハンドル か チャンネル ID")
        p.set_defaults(func=_cmd_edit)
    cs.add_parser("list", help="見張るチャンネルの一覧").set_defaults(func=_cmd_edit)
    w = cs.add_parser("watch", help="登録したチャンネルを見張り、配信が始まったら数える")
    r = cs.add_parser("record", help="指定した配信 1 本を数える")
    r.add_argument("video", help="動画 ID か URL")
    r.add_argument("--interval", type=float, default=MIN_WAIT_S, help="問い合わせの間隔の下限(秒)")
    r.add_argument("--out", help="保存先フォルダ(省略すると ~/.chapterlens/chat)")
    for p in (w, r):
        p.add_argument("--limit", type=int, default=DAILY_LIMIT, help="1 日の API 使用量の上限(単位)")
        p.add_argument("--key-env", default=KEY_ENV_DEFAULT, help="API キーを入れた環境変数の名前")
        p.set_defaults(func=_cmd_record)
    s = cs.add_parser("show", help="記録した件数の多い所を表示する")
    s.add_argument("video", help="動画 ID か URL")
    s.add_argument("--out", help="記録があるフォルダ")
    s.set_defaults(func=_cmd_show)
