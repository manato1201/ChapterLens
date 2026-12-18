import json
from datetime import datetime, timedelta, timezone

import pytest

from chapterlens.chatlog import BUCKET_S, ChatLog, purge_old

T0 = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
VID = "abcDEF12345"


def s(seconds):
    return timedelta(seconds=seconds)


def test_counts_bucket_by_30s_and_marks_gaps_as_none():
    log = ChatLog(VID, "UC1", T0)
    log.add_gap(0, 60)
    for at in (61, 89, 125):
        log.add(T0 + s(at))
    assert BUCKET_S == 30
    assert log.counts() == [None, None, 2, 0, 1]


def test_messages_before_the_start_are_not_counted():
    log = ChatLog(VID, "UC1", T0)
    log.add(T0 - s(5))
    assert log.counts() == [] and log.last_at is None


def test_overlapping_gaps_are_merged():
    log = ChatLog(VID, "UC1", T0)
    log.add_gap(0, 40)
    log.add_gap(100, 130)
    log.add_gap(30, 70)
    log.add_gap(50, 50)  # 長さ 0 は無視
    log.add_gap(-20, 0)  # 開始より前だけのものも無視
    assert log.gaps == [[0, 70], [100, 130]]
    assert log.counts() == [None, None, None, None, None]


def test_saved_file_has_only_counts_and_times(tmp_path):
    log = ChatLog(VID, "UC1", T0)
    log.add(T0 + s(5))
    path = log.save(tmp_path, now=T0 + s(10))
    data = json.loads(path.read_text("utf-8"))
    assert path.name == f"{VID}.json"
    assert set(data) == {
        "schema",
        "video_id",
        "channel_id",
        "bucket_s",
        "actual_start",
        "buckets",
        "gaps",
        "complete",
        "last_at",
        "fetched_at",
    }
    assert data["schema"] == "chapterlens/chatcounts@1" and data["buckets"] == {"0": 1}
    assert [p.name for p in tmp_path.iterdir()] == [path.name]  # 一時ファイルを残さない


def test_load_restores_counts_gaps_and_last_at(tmp_path):
    log = ChatLog(VID, "UC1", T0)
    log.add_gap(0, 30)
    log.add(T0 + s(45))
    log.complete = True
    back = ChatLog.load(log.save(tmp_path, now=T0 + s(60)))
    assert back.counts() == [None, 1] and back.complete is True
    assert (
        back.last_at == T0 + s(45)
        and back.channel_id == "UC1"
        and back.actual_start == T0
    )


def test_video_id_with_path_characters_is_rejected():
    for bad in ("../x", "a/b", "abc", "x" * 30, "abc.json"):
        with pytest.raises(ValueError):
            ChatLog(bad, "UC1", T0)


def test_purge_removes_only_records_older_than_30_days(tmp_path):
    now = T0 + timedelta(days=40)
    old = ChatLog("old_1234567", "UC1", T0)
    new = ChatLog("new_1234567", "UC1", T0)
    old.save(tmp_path, now=now - timedelta(days=31))
    new.save(tmp_path, now=now - timedelta(days=29))
    (tmp_path / "channels.json").write_text('["@a"]', "utf-8")
    (tmp_path / "quota.json").write_text('{"day": "x", "used": 1}', "utf-8")
    (tmp_path / "broken12345.json").write_text("{", "utf-8")
    assert purge_old(tmp_path, now) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "broken12345.json",
        "channels.json",
        "new_1234567.json",
        "quota.json",
    ]
    assert purge_old(tmp_path / "missing", now) == 0


def test_save_retries_when_windows_holds_the_file(tmp_path, monkeypatch):
    import chapterlens.chatlog as chatlog

    real, fails = chatlog.os.replace, [PermissionError(13, "busy")] * 2

    def flaky(src, dst):
        if fails:
            raise fails.pop()
        real(src, dst)

    monkeypatch.setattr(chatlog.os, "replace", flaky)
    monkeypatch.setattr(chatlog.time, "sleep", lambda s: None)
    log = ChatLog(VID, "UC1", T0)
    log.add(T0 + s(5))
    assert json.loads(log.save(tmp_path, now=T0).read_text("utf-8"))["buckets"] == {"0": 1}
