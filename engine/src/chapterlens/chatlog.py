"""配信中のチャット件数の保存。**件数と時刻だけ**を持つ(本文・投稿者・メッセージ ID は持たない)。

時刻は配信の開始(actual_start)からの秒。30 秒の枠ごとに数える。記録できなかった時間(gap)は、0 件ではなく「記録なし」にする。
保存は <home>/chat/<video_id>.json。最初に取得してから 30 日で消す。
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "chapterlens/chatcounts@1"
BUCKET_S = 30
KEEP_DAYS = 30
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{6,20}")


def check_video_id(video_id: str) -> str:
    if not _VIDEO_ID.fullmatch(video_id):
        raise ValueError(f"動画 ID の形ではありません: {video_id[:40]!r}")
    return video_id


def _aware(text: str) -> datetime:
    at = datetime.fromisoformat(text)
    if at.tzinfo is None:
        raise ValueError(f"時間帯の無い時刻です: {text}")
    return at


def write_json(path: Path, data) -> None:
    """一時ファイルに書いてから置き換える(途中で止まっても、前の内容が残る)。

    Windows では、別のプロセス(ウイルス対策など)が開いている瞬間は置き換えに失敗するので、少し待ってやり直す。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.2)
    finally:
        tmp.unlink(missing_ok=True)


class ChatLog:
    def __init__(self, video_id: str, channel_id: str, actual_start: datetime):
        self.video_id = check_video_id(video_id)
        self.channel_id = channel_id
        self.actual_start = actual_start
        self.buckets: dict[int, int] = {}
        self.gaps: list[list[float]] = []
        self.complete = False
        self.last_at: datetime | None = None  # 数えた中で最も新しい時刻(再開のとき、二重に数えないため)
        self.fetched_at: datetime | None = None  # 最初に保存した時刻(30 日の起点)

    def seconds(self, at: datetime) -> float:
        return (at - self.actual_start).total_seconds()

    def add(self, published_at: datetime) -> None:
        sec = self.seconds(published_at)
        if sec < 0:
            return
        i = int(sec // BUCKET_S)
        self.buckets[i] = self.buckets.get(i, 0) + 1
        if self.last_at is None or published_at > self.last_at:
            self.last_at = published_at

    def add_gap(self, from_s: float, to_s: float) -> None:
        from_s = max(0.0, from_s)
        if to_s <= from_s:
            return
        merged: list[list[float]] = []
        for a, b in sorted([*self.gaps, [from_s, to_s]]):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        self.gaps = merged

    def counts(self) -> list[int | None]:
        n = max(self.buckets, default=-1) + 1
        if self.gaps:
            n = max(n, math.ceil(self.gaps[-1][1] / BUCKET_S))
        out: list[int | None] = [self.buckets.get(i, 0) for i in range(n)]
        for a, b in self.gaps:
            for i in range(int(a // BUCKET_S), min(n, math.ceil(b / BUCKET_S))):
                out[i] = None
        return out

    def save(self, root: Path, now: datetime | None = None) -> Path:
        self.fetched_at = self.fetched_at or now or datetime.now(timezone.utc)
        path = Path(root) / f"{self.video_id}.json"
        write_json(path, {
            "schema": SCHEMA,
            "video_id": self.video_id,
            "channel_id": self.channel_id,
            "bucket_s": BUCKET_S,
            "actual_start": self.actual_start.isoformat(),
            "buckets": {str(i): n for i, n in sorted(self.buckets.items())},
            "gaps": self.gaps,
            "complete": self.complete,
            "last_at": self.last_at.isoformat() if self.last_at else None,
            "fetched_at": self.fetched_at.isoformat(),
        })
        return path

    @classmethod
    def load(cls, path: Path) -> "ChatLog":
        """読めなければ OSError、記録の形でなければ ValueError。"""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise ValueError("チャット件数の記録ではありません")
        try:
            log = cls(data["video_id"], data["channel_id"], _aware(data["actual_start"]))
            log.buckets = {int(i): int(n) for i, n in data["buckets"].items()}
            log.gaps = [[float(a), float(b)] for a, b in data["gaps"]]
            log.complete = bool(data["complete"])
            log.last_at = _aware(data["last_at"]) if data["last_at"] else None
            log.fetched_at = _aware(data["fetched_at"])
        except (KeyError, TypeError, AttributeError) as e:
            raise ValueError(f"チャット件数の記録が壊れています({type(e).__name__}: {e})") from e
        return log


def purge_old(root: Path, now: datetime, days: int = KEEP_DAYS) -> int:
    """30 日を過ぎた記録を消して、件数を返す。記録でないファイルには触らない。"""
    root = Path(root)
    removed = 0
    for path in root.glob("*.json") if root.is_dir() else []:
        try:
            log = ChatLog.load(path)
            if now - log.fetched_at > timedelta(days=days):
                path.unlink()
                removed += 1
        except (OSError, ValueError):
            continue
    return removed
