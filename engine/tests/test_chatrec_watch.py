import json
from datetime import datetime, timedelta, timezone

import pytest
from chapterlens.chatlog import ChatLog
from chapterlens.chatrec import Quota, Watcher, run
from chapterlens.ytapi import COST, YtError

T0 = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def detail(vid, *, chat="c", start=T0, end=None, channel="UC1"):
    return {
        "video_id": vid,
        "channel_id": channel,
        "chat_id": chat,
        "actual_start": start,
        "actual_end": end,
        "scheduled_start": T0 if start is None else None,
    }


class FakeYt:
    def __init__(self, videos, *, bad_channels=()):
        self.videos = videos  # {channel: [detail, ...]}
        self.bad_channels = set(bad_channels)
        self.units_used = 0
        self.calls = []
        self.n = 0

    def channel_uploads(self, channel):
        self.units_used += COST["channels"]
        self.calls.append(("channels", channel))
        if channel in self.bad_channels:
            raise YtError("channelNotFound")
        return channel, "uploads:" + channel

    def recent_video_ids(self, playlist, limit=5):
        self.units_used += COST["playlistItems"]
        self.calls.append(("playlistItems", playlist))
        return [d["video_id"] for d in self.videos.get(playlist.split(":", 1)[1], [])]

    def live_details(self, ids):
        if not ids:
            return []
        self.units_used += COST["videos"]
        self.calls.append(("videos", tuple(ids)))
        return [d for ds in self.videos.values() for d in ds if d["video_id"] in ids]

    def chat_page(self, chat_id, token):
        self.units_used += COST["liveChat/messages"]
        self.calls.append(("chat", chat_id))
        self.n += 1
        return {
            "items": [(f"m{self.n}", T0 + timedelta(seconds=30 * self.n + 5))],
            "next": "t",
            "wait_s": 5.0,
            "offline": False,
        }

    def count(self, kind):
        return sum(1 for c in self.calls if c[0] == kind)


def watcher(tmp_path, yt, channels=("@a",), limit=8000, **kw):
    return Watcher(yt, tmp_path, list(channels), Quota(tmp_path, limit), **kw)


def test_starts_one_session_per_live_video_and_skips_upcoming_and_vod(tmp_path):
    yt = FakeYt(
        {
            "@a": [
                detail("live_123456"),
                detail("soon_123456", start=None),
                detail("vod__123456", chat=None, end=T0),
            ]
        }
    )
    w = watcher(tmp_path, yt)
    w.tick(at(0))
    assert [(x["video_id"], x["state"]) for x in w.status()] == [
        ("live_123456", "recording"),
        ("soon_123456", "skipped"),
    ]
    w.tick(at(300))
    assert (
        yt.calls.count(("videos", ("soon_123456",))) == 1
    )  # 終わった配信は、二度と問い合わせない


def test_live_stream_without_chat_is_reported(tmp_path):
    w = watcher(tmp_path, FakeYt({"@a": [detail("nochat_1234", chat=None)]}))
    w.tick(at(0))
    assert w.status() == [
        {
            "video_id": "nochat_1234",
            "channel": "UC1",
            "state": "skipped",
            "reason": "no chat",
        }
    ]


def test_discovery_runs_every_300s_not_every_tick(tmp_path):
    yt = FakeYt({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt)
    assert w.tick(at(0)) == at(30)
    for t in range(30, 300, 30):
        w.tick(at(t))
    assert yt.count("playlistItems") == 1
    w.tick(at(300))
    assert yt.count("playlistItems") == 2 and yt.count("channels") == 1


def test_stops_before_exceeding_daily_limit(tmp_path):
    yt = FakeYt({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt, limit=12)
    w.tick(at(0))
    wake = w.tick(at(30))
    assert yt.units_used <= 12 and yt.count("chat") == 1
    assert w.status()[0]["state"] == "quota" and wake > at(30)


def test_quota_resets_on_the_pacific_day(tmp_path):
    q = Quota(tmp_path, limit=10)
    q.add(10, datetime(2026, 12, 18, 7, 0, tzinfo=timezone.utc))  # 太平洋時間では 17 日
    assert not q.allows(1, datetime(2026, 12, 18, 7, 59, tzinfo=timezone.utc))
    assert q.allows(10, datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc))


def test_channel_error_does_not_stop_other_channels(tmp_path):
    yt = FakeYt({"@b": [detail("live_123456")]}, bad_channels={"@a"})
    w = watcher(tmp_path, yt, channels=("@a", "@b"))
    w.tick(at(0))
    states = {(x["video_id"], x["state"], x["reason"]) for x in w.status()}
    assert states == {
        ("", "error", "channelNotFound"),
        ("live_123456", "recording", ""),
    }


def test_two_sessions_keep_their_own_schedule(tmp_path):
    yt = FakeYt({"@a": [detail("live_111111", chat="c1")], "@b": []})
    w = watcher(tmp_path, yt, channels=("@a", "@b"), discover_every_s=10)
    w.tick(at(0))
    yt.videos["@b"] = [detail("live_222222", chat="c2")]
    w.tick(at(10))
    w.tick(at(30))
    w.tick(at(40))
    assert [c[1] for c in yt.calls if c[0] == "chat"] == ["c1", "c2", "c1", "c2"]


def test_saves_every_five_minutes_and_on_close(tmp_path):
    yt = FakeYt({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt)
    path = tmp_path / "live_123456.json"
    w.tick(at(0))
    w.tick(at(30))
    first = json.loads(path.read_text("utf-8"))["buckets"]
    for t in range(60, 301, 30):
        w.tick(at(t))
    second = json.loads(path.read_text("utf-8"))["buckets"]
    assert len(second) > len(first)
    w.tick(at(330))
    w.close(at(331))
    assert len(json.loads(path.read_text("utf-8"))["buckets"]) > len(second)


def test_purge_runs_once_a_day(tmp_path):
    old = ChatLog("old_1234567", "UC1", T0)
    old.save(tmp_path, now=T0 - timedelta(days=40))
    w = watcher(tmp_path, FakeYt({}))
    w.tick(at(0))
    assert not (tmp_path / "old_1234567.json").exists()
    old.fetched_at = None
    old.save(tmp_path, now=T0 - timedelta(days=40))
    w.tick(at(300))
    assert (tmp_path / "old_1234567.json").exists()
    w.tick(at(86400 + 1))
    assert not (tmp_path / "old_1234567.json").exists()


def test_single_video_mode_ends_when_the_video_is_not_live(tmp_path):
    yt = FakeYt({"x": [detail("vod__123456", chat=None, end=T0)]})
    w = watcher(tmp_path, yt, channels=(), videos=["vod__123456"])
    w.tick(at(0))
    assert w.finished() and w.status()[0]["reason"] == "not live"
    assert yt.count("playlistItems") == 0


def test_run_saves_on_ctrl_c(tmp_path):
    yt = FakeYt({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt)
    now = [at(0)]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += timedelta(seconds=seconds)
        if len(sleeps) == 3:
            raise KeyboardInterrupt

    run(w, clock=lambda: now[0], sleep=sleep)
    assert sleeps == [30, 30, 30]
    assert (
        len(json.loads((tmp_path / "live_123456.json").read_text("utf-8"))["buckets"])
        == 3
    )


def test_bad_key_in_single_video_mode_finishes_instead_of_looping(tmp_path):
    class BadKey(FakeYt):
        def live_details(self, ids):
            raise YtError("keyInvalid", 400)

    w = watcher(tmp_path, BadKey({}), channels=(), videos=["live_123456"])
    w.tick(at(0))
    assert w.finished() and w.status()[0]["reason"] == "keyInvalid"


def test_two_processes_share_the_daily_usage_without_overwriting_each_other(tmp_path):
    a, b = Quota(tmp_path, 100, owner="a"), Quota(tmp_path, 100, owner="b")
    a.add(5, at(0))
    b.add(7, at(0))
    a.add(5, at(1))
    assert a.used(at(2)) == 17 and b.used(at(2)) == 17
    a.add(1, at(86400))  # 翌日: 前の日のファイルは残さない
    assert [p.name for p in sorted(tmp_path.glob("quota*.json"))] == ["quota-a.json"]


def test_a_failing_disk_does_not_stop_the_recording(tmp_path, monkeypatch):
    import chapterlens.chatlog as chatlog

    def broken(src, dst):
        raise PermissionError(13, "busy")

    real = chatlog.os.replace
    monkeypatch.setattr(chatlog.os, "replace", broken)
    monkeypatch.setattr(chatlog.time, "sleep", lambda s: None)
    yt = FakeYt({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt, limit=18)
    w.tick(at(0))
    w.tick(at(30))
    assert yt.count("chat") == 2
    assert w.status()[0]["state"] == "recording" and "保存" in w.status()[0]["reason"]
    w.tick(at(60))
    assert yt.units_used <= 18 and yt.count("chat") == 3  # 書けなくても、使った量は数える
    w.close(at(61))  # 閉じるときも落ちない
    monkeypatch.setattr(chatlog.os, "replace", real)
    w.close(at(62))
    assert (tmp_path / "live_123456.json").exists()


def rows(w):
    return [(x["video_id"], x["state"], x["reason"]) for x in w.status()]


def test_upcoming_stream_found_by_watch_is_shown_until_it_starts(tmp_path):
    yt = FakeYt({"@a": [detail("soon_123456", start=None)]})
    w = watcher(tmp_path, yt)
    w.tick(at(0))
    assert rows(w) == [("soon_123456", "skipped", "upcoming")]
    yt.videos["@a"] = [detail("soon_123456")]
    w.tick(at(300))
    assert rows(w) == [("soon_123456", "recording", "")]


def test_upcoming_stream_that_ended_unseen_leaves_the_status(tmp_path):
    yt = FakeYt({"@a": [detail("soon_123456", start=None)]})
    w = watcher(tmp_path, yt)
    w.tick(at(0))
    yt.videos["@a"] = [detail("soon_123456", chat=None, end=at(100))]
    w.tick(at(300))
    assert rows(w) == []


def test_recording_stopped_by_the_daily_limit_stays_in_the_status(tmp_path):
    class Spent(FakeYt):
        def chat_page(self, chat_id, token):
            if self.n:
                self.units_used += COST["liveChat/messages"]
                raise YtError("quotaExceeded", 403)
            return super().chat_page(chat_id, token)

    yt = Spent({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt)
    w.tick(at(0))
    w.tick(at(30))
    assert rows(w) == [("live_123456", "quota", "")]
    w.tick(at(300))  # 同じ日は見つけ直せないが、止まっていることは残る
    assert rows(w) == [("live_123456", "quota", "")]
    yt.n = 0
    w.tick(at(86400))  # 翌日は再開する
    assert rows(w) == [("live_123456", "recording", "")]


class SpentChat(FakeYt):
    """1 回目の問い合わせのあと、チャットの取得が API の上限で断られる。"""

    def chat_page(self, chat_id, token):
        if self.n:
            self.units_used += COST["liveChat/messages"]
            self.calls.append(("chat", chat_id))
            raise YtError("quotaExceeded", 403)
        return super().chat_page(chat_id, token)


def test_quota_refusal_while_recording_stops_all_calls_until_the_next_day(tmp_path):
    yt = SpentChat({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt)
    w.tick(at(0))
    w.tick(at(30))
    calls = len(yt.calls)
    for t in (300, 600, 900):
        w.tick(at(t))
    assert len(yt.calls) == calls  # 上限と言われたら、その日はもう問い合わせない
    assert ("live_123456", "quota", "") in rows(w)


def test_quota_stopped_session_is_released_after_a_late_save(tmp_path, monkeypatch):
    import chapterlens.chatlog as chatlog

    real = chatlog.os.replace

    def busy(src, dst):
        if dst.name == "live_123456.json":
            raise PermissionError(13, "busy")
        return real(src, dst)

    monkeypatch.setattr(chatlog.os, "replace", busy)
    monkeypatch.setattr(chatlog.time, "sleep", lambda s: None)
    yt = SpentChat({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt)
    w.tick(at(0))
    w.tick(at(30))
    assert "live_123456" in w.sessions  # 書けるまでは持っておく
    monkeypatch.setattr(chatlog.os, "replace", real)
    w.tick(at(60))
    assert "live_123456" not in w.sessions and (tmp_path / "live_123456.json").exists()
    yt.n = 0
    w.tick(at(86400))
    assert ("live_123456", "recording", "") in rows(w)  # 翌日は再開する


@pytest.mark.parametrize(
    ("channels", "videos", "row"),
    [(("@a",), [], ("", "@a")), ((), ["live_123456"], ("live_123456", ""))],
)
def test_waiting_for_the_daily_limit_is_visible_before_any_recording(tmp_path, channels, videos, row):
    w = watcher(tmp_path, FakeYt({"@a": [detail("live_123456")]}), channels=channels, limit=0, videos=videos)
    w.tick(at(0))
    assert [(x["video_id"], x["channel"], x["state"]) for x in w.status()] == [(*row, "quota")]


def test_pausing_at_the_limit_saves_what_was_counted(tmp_path):
    yt = FakeYt({"@a": [detail("live_123456")]})
    w = watcher(tmp_path, yt, limit=17)
    for t in (0, 30, 60):
        w.tick(at(t))
    assert rows(w) == [("live_123456", "quota", "")]
    saved = json.loads((tmp_path / "live_123456.json").read_text("utf-8"))["buckets"]
    assert sum(saved.values()) == 2
