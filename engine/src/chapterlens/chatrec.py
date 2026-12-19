"""配信中のチャット件数の記録。1 本の配信(Session)と、指定チャンネルの見張り(Watcher)。

時計と通信は外から渡す(テストは通信なし)。記録できなかった時間は、必ず gap にする:
参加より前・長い遅れ(スリープなど)・失敗から戻るまで・1 回で 2000 件に達したとき。
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .chatlog import ChatLog, check_video_id, purge_old, write_json
from .ytapi import CHAT_PAGE_SIZE, COST, YtError

MIN_WAIT_S = 30.0
MAX_BACKOFF_S = 300.0
LATE_S = 60.0  # 予定よりこれだけ遅れたら、その間は記録なしにする
SEEN_MAX = 5000  # 重複を除くために覚えておく ID の数(保存はしない)
DAILY_LIMIT = 8000  # 1 日に使う上限(公式の枠は 10,000)
SAVE_EVERY_S = 300.0


class Session:
    def __init__(self, yt, details: dict, log: ChatLog, now: datetime, *, min_wait_s: float = MIN_WAIT_S):
        self.yt = yt
        self.log = log
        self.video_id = details["video_id"]
        self.chat_id = details["chat_id"]
        self.min_wait_s = min_wait_s
        self.next_at = now
        self.done = False
        self.reason = ""
        self.seen_ids: dict[str, None] = {}
        self._token: str | None = None
        self._backoff = 0.0
        self._last_ok = now  # ここまでは記録できている
        log.complete = False
        # 参加(再開)より前は、記録なし。応答に過去分が入っていても数えない
        start = log.seconds(log.last_at) if log.last_at else 0.0
        log.add_gap(start, log.seconds(now))
        self._floor = max(now, log.last_at) if log.last_at else now

    def _lost(self, now: datetime) -> None:
        """前回の成功から now までを記録なしにして、最新の位置から取り直す。"""
        self.log.add_gap(self.log.seconds(self._last_ok), self.log.seconds(now))
        self._token = None
        self._floor = now

    def _finish(self, reason: str, now: datetime, *, missed: bool = False) -> None:
        self.done = True
        self.reason = reason
        if missed:  # 寝ていた・つながらなかった間に終わった(止まった): その間は記録なし
            self.log.add_gap(self.log.seconds(self._last_ok), self.log.seconds(now))
        elif reason == "ended":
            self.log.complete = True

    def step(self, now: datetime) -> None:
        if self.done:
            return
        if self._backoff or (now - self.next_at).total_seconds() >= LATE_S:
            resync = True
            self._token = None
        else:
            resync = False
        try:
            page = self.yt.chat_page(self.chat_id, self._token)
        except YtError as e:
            self._failed(e, now)
            return
        if resync:
            self._lost(now)
        self._backoff = 0.0
        for message_id, at in page["items"]:
            if at < self._floor or message_id in self.seen_ids:
                continue
            self.seen_ids[message_id] = None
            self.log.add(at)
        while len(self.seen_ids) > SEEN_MAX:
            del self.seen_ids[next(iter(self.seen_ids))]
        if len(page["items"]) >= CHAT_PAGE_SIZE:  # 取りこぼしの疑い
            self.log.add_gap(self.log.seconds(self._last_ok), self.log.seconds(now))
        self._token = page["next"]
        self._last_ok = now
        self.next_at = now + timedelta(seconds=max(page["wait_s"], self.min_wait_s))
        if page["offline"]:
            self._finish("ended", now, missed=resync)  # 離れていた間に終わったなら「最後まで」ではない

    def _failed(self, e: YtError, now: datetime) -> None:
        missed = bool(self._backoff) or (now - self.next_at).total_seconds() >= LATE_S
        if e.reason in ("liveChatEnded", "liveChatNotFound"):
            self._finish("ended", now, missed=missed)
        elif e.reason == "liveChatDisabled":
            self._finish("disabled", now, missed=missed)
        elif e.reason in ("quotaExceeded", "dailyLimitExceeded"):
            self._finish("quota", now, missed=missed)
        elif e.reason in ("network", "rateLimitExceeded", "pageTokenInvalid") or e.status >= 500:
            # 次に成功したとき、間を記録なしにして取り直す(_backoff が立っている間)
            base = self.min_wait_s if e.reason == "pageTokenInvalid" else (self._backoff or self.min_wait_s) * 2
            self._backoff = min(MAX_BACKOFF_S, base)
            self.next_at = now + timedelta(seconds=self._backoff)
        else:
            self._finish(f"error:{e.reason}", now, missed=missed)


class Quota:
    """1 日の使用量。公式の枠は太平洋時間の 0 時に戻る(UTC-8 で数える。夏時間の 1 時間は許す)。

    同時に動くプロセスが上書きし合わないように、プロセスごとに <root>/quota-<pid>.json へ書き、合計して読む。
    """

    def __init__(self, root: Path, limit: int = DAILY_LIMIT, *, owner: str | None = None):
        self.root = Path(root)
        self.path = self.root / f"quota-{owner or os.getpid()}.json"
        self.limit = limit
        self._unsaved: dict[str, int] = {}  # 書けなかった分(上限の確認には数える)

    def _day(self, now: datetime) -> str:
        return (now.astimezone(timezone.utc) - timedelta(hours=8)).date().isoformat()

    @staticmethod
    def _read(path: Path) -> tuple[str, int]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return str(data["day"]), int(data["used"])
        except (OSError, ValueError, KeyError, TypeError):
            return "", 0

    def used(self, now: datetime) -> int:
        day = self._day(now)
        total = self._unsaved.get(day, 0)
        for path in self.root.glob("quota-*.json"):
            saved_day, used = self._read(path)
            total += used if saved_day == day else 0
        return total

    def add(self, units: int, now: datetime) -> None:
        if not units:
            return
        day = self._day(now)
        saved_day, saved = self._read(self.path)
        saved = saved if saved_day == day else 0
        total = saved + self._unsaved.pop(day, 0) + units
        try:
            write_json(self.path, {"day": day, "used": total})
            for path in self.root.glob("quota-*.json"):
                old_day = self._read(path)[0]
                if old_day and old_day < day:
                    path.unlink(missing_ok=True)
        except OSError:
            self._unsaved[day] = total - saved

    def allows(self, units: int, now: datetime) -> bool:
        return self.used(now) + units <= self.limit


class _OverLimit(Exception):
    pass


def _transient(e: YtError) -> bool:
    return e.reason in ("network", "rateLimitExceeded") or e.status >= 500


class Watcher:
    """指定チャンネル(と、直接指定した動画)を見張って、配信中のものを記録する。"""

    def __init__(self, yt, root: Path, channels: list[str], quota: Quota, *, videos: list[str] = (),
                 discover_every_s: float = 300.0, min_wait_s: float = MIN_WAIT_S):
        self.yt = yt
        self.root = Path(root)
        self.channels = list(channels)
        self.videos = [check_video_id(v) for v in videos]
        self.quota = quota
        self.discover_every = timedelta(seconds=discover_every_s)
        self.min_wait_s = min_wait_s
        self.sessions: dict[str, Session] = {}
        self._channel_of: dict[str, str] = {}
        self._uploads: dict[str, str] = {}
        self._errors: dict[str, str] = {}  # チャンネル → 失敗の理由
        self._skipped: dict[str, tuple[str, str]] = {}  # 動画 → (チャンネル, 理由)
        self._ended: set[str] = set()  # 終わった配信・普通の動画。二度と問い合わせない
        self._paused: set[str] = set()  # 上限で止めている記録
        self._stopped: dict[str, str] = {}  # API の上限で打ち切った動画 → チャンネル(再開できるまで表示に残す)
        self._saved: dict[str, datetime] = {}
        self._unsaved: set[str] = set()  # 保存に失敗して、次にやり直す記録
        self._next_discover: datetime | None = None
        self._purged: datetime | None = None
        self._resolved = False
        self._limited = False  # 上限で、配信を探せていない

    def _spend(self, cost: int, now: datetime, call, *args):
        if not self.quota.allows(cost, now):
            raise _OverLimit
        before = self.yt.units_used
        try:
            return call(*args)
        except YtError as e:
            if e.reason in ("quotaExceeded", "dailyLimitExceeded"):
                self.quota.add(self.quota.limit, now)
            raise
        finally:
            self.quota.add(self.yt.units_used - before, now)

    def _candidates(self, now: datetime) -> list[str]:
        found = list(self.videos)
        for channel in self.channels:
            try:
                if channel not in self._uploads:
                    _, self._uploads[channel] = self._spend(COST["channels"], now, self.yt.channel_uploads, channel)
                found += self._spend(COST["playlistItems"], now, self.yt.recent_video_ids, self._uploads[channel])
                self._errors.pop(channel, None)
            except YtError as e:
                self._errors[channel] = e.reason
        return [v for v in dict.fromkeys(found) if v not in self.sessions and v not in self._ended]

    def _discover(self, now: datetime) -> None:
        self._limited = False
        try:
            ids = self._candidates(now)
            details = []
            if ids:
                details = self._spend(COST["videos"] * ((len(ids) + 49) // 50), now, self.yt.live_details, ids)
        except _OverLimit:
            self._limited = True
            return
        except YtError as e:
            if not _transient(e):  # 直接指定の動画は、直らない失敗なら待たない
                for video_id in self.videos:
                    self._skipped[video_id] = ("", e.reason)
                self._resolved = True
            return
        for d in details:
            self._open(d, now)
        for video_id in set(ids) & set(self.videos) - {d["video_id"] for d in details}:
            self._skipped[video_id] = ("", "not found")
        self._resolved = True

    def _open(self, d: dict, now: datetime) -> None:
        video_id, channel = d["video_id"], d["channel_id"]
        live = d["actual_start"] is not None and d["actual_end"] is None
        if not live:
            if d["actual_end"] is None and d["scheduled_start"] is not None:  # 配信予定: 次もまた確かめる
                self._skipped[video_id] = (channel, "upcoming")
                return
            self._ended.add(video_id)
            self._stopped.pop(video_id, None)
            if video_id in self.videos:
                self._skipped[video_id] = (channel, "not live")
            else:
                self._skipped.pop(video_id, None)
            return
        if not d["chat_id"]:
            self._skipped[video_id] = (channel, "no chat")
            return
        try:
            path = self.root / f"{check_video_id(video_id)}.json"
        except ValueError:
            return
        try:
            log = ChatLog.load(path)
        except (OSError, ValueError):
            log = ChatLog(video_id, channel, d["actual_start"])
        self._skipped.pop(video_id, None)
        self._stopped.pop(video_id, None)
        self._channel_of[video_id] = channel
        self.sessions[video_id] = Session(self.yt, d, log, now, min_wait_s=self.min_wait_s)

    def _save(self, video_id: str, now: datetime) -> None:
        """保存できなくても記録は続ける(次の回でやり直す)。"""
        try:
            self.sessions[video_id].log.save(self.root, now=now)
        except OSError:
            self._unsaved.add(video_id)
            return
        self._unsaved.discard(video_id)
        self._saved[video_id] = now

    def tick(self, now: datetime) -> datetime:
        if self._purged is None or now - self._purged >= timedelta(days=1):
            purge_old(self.root, now)
            self._purged = now
        if self._next_discover is None or now >= self._next_discover:
            self._discover(now)
            self._next_discover = now + self.discover_every
        for video_id, session in list(self.sessions.items()):
            if not session.done:
                if now >= session.next_at:
                    self._poll(video_id, session, now)
            elif video_id in self._unsaved:
                self._save(video_id, now)
            # 上限で打ち切った記録は、書けたら手放す(日が変わったら、見つけ直して再開する)
            if session.reason == "quota" and video_id not in self._unsaved:
                del self.sessions[video_id]
                self._stopped[video_id] = self._channel_of[video_id]

        wakes = [self._next_discover]
        for video_id, session in self.sessions.items():
            if not session.done:
                wakes.append(now + timedelta(seconds=SAVE_EVERY_S) if video_id in self._paused else session.next_at)
        return max(min(wakes), now + timedelta(seconds=1))

    def _poll(self, video_id: str, session: Session, now: datetime) -> None:
        """1 回問い合わせて、必要なら保存する。"""
        try:
            self._spend(COST["liveChat/messages"], now, session.step, now)
        except _OverLimit:
            if video_id not in self._paused or video_id in self._unsaved:  # 止まる前に、数えた分を書く
                self._save(video_id, now)
            self._paused.add(video_id)
            return
        self._paused.discard(video_id)
        if session.reason == "quota":  # API が上限と言った: 手元の数に関係なく、この日はもう問い合わせない
            self.quota.add(self.quota.limit, now)
        saved = self._saved.get(video_id)
        if session.done or saved is None or video_id in self._unsaved or (now - saved).total_seconds() >= SAVE_EVERY_S:
            self._save(video_id, now)

    def finished(self) -> bool:
        return not self.channels and self._resolved and all(s.done for s in self.sessions.values())

    def status(self) -> list[dict]:
        out = [{"video_id": "", "channel": c, "state": "error", "reason": r} for c, r in self._errors.items()]
        for video_id, s in self.sessions.items():
            state = "done" if s.done else "quota" if video_id in self._paused else "recording"
            reason = "保存に失敗(次の回でやり直す)" if video_id in self._unsaved else s.reason
            out.append({"video_id": video_id, "channel": self._channel_of[video_id], "state": state, "reason": reason})
        out += [{"video_id": v, "channel": c, "state": "quota", "reason": ""} for v, c in self._stopped.items()]
        out += [{"video_id": v, "channel": c, "state": "skipped", "reason": r} for v, (c, r) in self._skipped.items()]
        if self._limited and not self.sessions and not self._stopped:  # 何も出ないまま待っているように見せない
            waiting = [(v, "") for v in self.videos] + [("", c) for c in self.channels]
            out += [{"video_id": v, "channel": c, "state": "quota", "reason": ""} for v, c in waiting]
        return out

    def close(self, now: datetime) -> None:
        for video_id in self.sessions:
            self._save(video_id, now)
            if video_id in self._unsaved:
                print(f"エラー: {video_id} の記録を保存できませんでした", file=sys.stderr)


def run(watcher: Watcher, clock=lambda: datetime.now(timezone.utc), sleep=time.sleep, on_tick=None) -> None:
    """Ctrl+C か、直接指定の配信が全部終わるまで回す。終わるときは必ず保存する。"""
    try:
        while True:
            wake = watcher.tick(clock())
            if on_tick:
                on_tick(watcher)
            if watcher.finished():
                break
            sleep(max(1.0, (wake - clock()).total_seconds()))
    except KeyboardInterrupt:
        pass
    finally:
        watcher.close(clock())
