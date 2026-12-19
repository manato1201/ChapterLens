from datetime import datetime, timedelta, timezone

from chapterlens.chatlog import ChatLog
from chapterlens.chatrec import Session
from chapterlens.ytapi import YtError

T0 = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
VID = "abcDEF12345"


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def page(*msgs, next="n", wait=5.0, offline=False):
    return {
        "items": [(m, at(t)) for m, t in msgs],
        "next": next,
        "wait_s": wait,
        "offline": offline,
    }


class FakeYt:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.tokens = []

    def chat_page(self, chat_id, page_token):
        self.tokens.append(page_token)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def make(*responses, join=0, log=None, **kw):
    log = log or ChatLog(VID, "UC1", T0)
    yt = FakeYt(*responses)
    return yt, log, Session(yt, {"video_id": VID, "chat_id": "c1"}, log, at(join), **kw)


def total(log):
    return sum(c or 0 for c in log.counts())


def test_waits_at_least_30_seconds_even_if_api_says_5():
    _, _, s = make(page(wait=5.0), page(wait=45.0))
    s.step(at(0))
    assert s.next_at == at(30)
    s.step(at(30))
    assert s.next_at == at(75)


def test_min_wait_can_be_lowered_but_api_interval_is_respected():
    _, _, s = make(page(wait=12.0), min_wait_s=10)
    s.step(at(0))
    assert s.next_at == at(12)


def test_same_message_in_two_pages_is_counted_once_and_token_is_passed():
    yt, log, s = make(page(("m1", 10), next="a"), page(("m1", 10), next="b"))
    s.step(at(0))
    s.step(at(30))
    assert total(log) == 1 and yt.tokens == [None, "a"]


def test_join_midway_leaves_gap_before_first_poll():
    _, log, s = make(page(("old", 20), ("new", 130)), join=120)
    s.step(at(120))
    assert log.counts()[:4] == [None] * 4 and total(log) == 1
    assert log.buckets == {4: 1}  # 参加より前の過去分は、数えない


def test_resume_does_not_recount_messages_before_last_at():
    log = ChatLog(VID, "UC1", T0)
    log.add(at(10))
    log.add(at(100))
    _, log, s = make(page(("x", 10), ("y", 100), ("z", 320)), join=300, log=log)
    s.step(at(300))
    assert log.buckets == {0: 1, 3: 1, 10: 1}
    assert log.gaps == [[100, 300]]


def test_sleep_longer_than_expected_becomes_gap():
    yt, log, s = make(
        page(("a", 10), next="t1"),
        page(("lost", 300), ("b", 640), next="t2"),
        page(("c", 670)),
    )
    s.step(at(0))
    s.step(at(630))  # 予定は 30 秒後。10 分遅れた
    assert log.counts()[1:21] == [None] * 20
    assert yt.tokens[-1] is None  # 古い続き番号は使わない
    assert "lost" not in s.seen_ids and log.buckets == {0: 1, 21: 1}


def test_small_delay_is_not_a_gap():
    _, log, s = make(page(next="t1"), page())
    s.step(at(0))
    s.step(at(75))
    assert log.gaps == []


def test_full_page_marks_the_window_as_uncertain():
    full = page(*[(f"m{i}", 31 + i % 20) for i in range(2000)])
    _, log, s = make(page(), full)
    s.step(at(0))
    s.step(at(60))
    assert log.counts()[1] is None and log.gaps == [[0, 60]]


def test_ended_and_disabled_finish_without_exception():
    _, log, s = make(YtError("liveChatEnded", 403))
    s.step(at(0))
    assert (s.done, s.reason, log.complete) == (True, "ended", True)
    _, _, s = make(page(("a", 10), offline=True))
    s.step(at(0))
    assert (s.done, s.reason) == (True, "ended")
    _, log, s = make(YtError("liveChatDisabled", 403))
    s.step(at(0))
    assert (s.done, s.reason, log.complete) == (True, "disabled", False)
    s.step(at(30))  # 終わった後は何もしない


def test_quota_and_unknown_errors_stop_the_session():
    _, _, s = make(YtError("quotaExceeded", 403))
    s.step(at(0))
    assert (s.done, s.reason) == (True, "quota")
    _, _, s = make(YtError("keyInvalid", 400))
    s.step(at(0))
    assert (s.done, s.reason) == (True, "error:keyInvalid")


def test_network_error_backs_off_and_caps_at_300s():
    _, _, s = make(*[YtError("network")] * 6)
    now, waits = at(0), []
    for _ in range(6):
        s.step(now)
        waits.append((s.next_at - now).total_seconds())
        now = s.next_at
    assert waits == [60, 120, 240, 300, 300, 300] and not s.done


def test_recovery_after_errors_leaves_gap_and_resets_the_interval():
    yt, log, s = make(
        page(("a", 10), next="t"),
        YtError("rateLimitExceeded", 403),
        YtError("backendError", 503),
        page(("b", 400)),
        page(),
    )
    s.step(at(0))
    s.step(at(30))
    s.step(at(90))
    s.step(at(210))
    assert log.gaps == [[0, 210]] and yt.tokens[-1] is None
    assert s.next_at == at(240)


def test_invalid_page_token_restarts_without_it():
    yt, log, s = make(page(next="bad"), YtError("pageTokenInvalid", 400), page())
    s.step(at(0))
    s.step(at(30))
    assert not s.done
    s.step(at(60))
    assert yt.tokens == [None, "bad", None] and log.gaps


def test_stream_that_ends_while_we_were_away_is_not_reported_as_complete():
    _, log, s = make(page(("a", 10), next="t"), page(next="t2"), YtError("liveChatEnded", 403))
    s.step(at(0))
    s.step(at(30))
    s.step(at(7230))  # スリープから戻ったら、終わっていた
    assert (s.done, s.reason, log.complete) == (True, "ended", False)
    assert log.gaps == [[30, 7230]]


def test_stopping_after_failures_leaves_a_gap():
    _, log, s = make(page(next="t"), YtError("network"), YtError("quotaExceeded", 403))
    s.step(at(0))
    s.step(at(30))
    s.step(at(90))
    assert s.reason == "quota" and log.gaps == [[0, 90]]


def test_offline_page_after_sleeping_is_not_reported_as_complete():
    _, log, s = make(page(("m1", 10)), page(offline=True))
    s.step(at(0))
    s.step(at(3600))  # 寝ていた間に配信が終わった
    assert s.done and s.reason == "ended" and not log.complete
    assert log.gaps == [[0.0, 3600.0]]
