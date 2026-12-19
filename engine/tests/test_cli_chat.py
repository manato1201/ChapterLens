import json
from datetime import datetime, timedelta, timezone

import pytest

from chapterlens import cli_chat
from chapterlens.chatlog import ChatLog
from chapterlens.cli import main

T0 = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
VID = "abcDEF12345"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAPTERLENS_HOME", str(tmp_path))
    monkeypatch.delenv("CHAPTERLENS_YT_KEY", raising=False)
    return tmp_path


def test_add_list_remove(capsys, home):
    assert main(["chat", "add", "@somebody"]) == 0
    assert main(["chat", "add", "@somebody"]) == 0
    assert main(["chat", "add", "UC" + "a" * 22]) == 0
    assert json.loads((home / "chat" / "channels.json").read_text("utf-8")) == ["@somebody", "UC" + "a" * 22]
    capsys.readouterr()
    assert main(["chat", "list"]) == 0
    assert capsys.readouterr().out.split() == ["@somebody", "UC" + "a" * 22]
    assert main(["chat", "remove", "@somebody"]) == 0
    assert main(["chat", "remove", "@somebody"]) == 1
    assert main(["chat", "add", "somebody"]) == 1  # @ も UC も無いものは受け付けない


@pytest.mark.parametrize("argv", [["chat", "watch"], ["chat", "record", VID]])
def test_missing_key_names_the_environment_variable(argv, capsys):
    main(["chat", "add", "@somebody"])
    capsys.readouterr()
    assert main(argv) == 1
    assert "CHAPTERLENS_YT_KEY" in capsys.readouterr().err


def test_watch_without_channels_says_how_to_add(monkeypatch, capsys):
    monkeypatch.setenv("CHAPTERLENS_YT_KEY", "SECRET-KEY")
    assert main(["chat", "watch"]) == 1
    assert "chat add" in capsys.readouterr().err


@pytest.mark.parametrize("given", [VID, f"https://www.youtube.com/watch?v={VID}&t=10s",
                                   f"https://youtu.be/{VID}?si=x", f"https://www.youtube.com/live/{VID}"])
def test_video_id_from_url(given):
    assert cli_chat.video_id_of(given) == VID


def test_record_says_when_the_video_is_not_live(monkeypatch, capsys):
    class NotLive:
        units_used = 0

        def __init__(self, key):
            pass

        def live_details(self, ids):
            return [{"video_id": VID, "channel_id": "UC1", "chat_id": None, "actual_start": T0,
                     "actual_end": T0, "scheduled_start": None}]

    monkeypatch.setenv("CHAPTERLENS_YT_KEY", "SECRET-KEY")
    monkeypatch.setattr(cli_chat, "YouTube", NotLive)
    assert main(["chat", "record", VID]) == 1
    out = capsys.readouterr()
    assert "配信中ではありません" in out.out + out.err and "SECRET-KEY" not in out.out + out.err


def test_record_rejects_too_short_interval(monkeypatch, capsys):
    monkeypatch.setenv("CHAPTERLENS_YT_KEY", "k")
    assert main(["chat", "record", VID, "--interval", "5"]) == 1
    assert "10" in capsys.readouterr().err


def test_show_lists_peaks_and_separates_missing_time_from_zero(home, capsys):
    log = ChatLog(VID, "UC1", T0)
    log.add_gap(0, 3600)
    for _ in range(5):
        log.add(T0 + timedelta(seconds=3725))
    log.add(T0 + timedelta(seconds=3790))
    log.save(home / "chat", now=T0)
    assert main(["chat", "show", VID]) == 0
    out = capsys.readouterr().out
    lines = [ln for ln in out.splitlines() if "youtu.be" in ln]
    assert lines[0].startswith("1:02:00") and "5 件" in lines[0] and f"https://youtu.be/{VID}?t=3720" in lines[0]
    assert len(lines) == 2  # 0 件の枠と記録なしの枠は、山に出さない
    assert "記録なし" in out and "0:00:00〜1:00:00" in out


def test_show_without_a_record(capsys):
    assert main(["chat", "show", VID]) == 1
    assert "記録がありません" in capsys.readouterr().err
    assert main(["chat", "show", "../x"]) == 1


@pytest.mark.parametrize("broken", ["{", '{"a": 1}', "[1, 2]"])
def test_broken_channel_list_is_an_error_not_a_traceback(home, capsys, broken):
    (home / "chat").mkdir()
    (home / "chat" / "channels.json").write_text(broken, encoding="utf-8")
    assert main(["chat", "list"]) == 1
    assert "channels.json" in capsys.readouterr().err


def test_show_with_a_broken_record_is_an_error_not_a_traceback(home, capsys):
    ChatLog(VID, "UC1", T0).save(home / "chat", now=T0)
    path = home / "chat" / f"{VID}.json"
    data = json.loads(path.read_text("utf-8"))
    data["buckets"] = [1, 2]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main(["chat", "show", VID]) == 1
    assert "エラー" in capsys.readouterr().err
