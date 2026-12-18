import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from chapterlens.ytapi import YouTube, YtError

KEY = "SECRET-KEY"


def fake(*responses, status=200):
    calls = []
    queue = list(responses)

    def fetch(url, headers):
        calls.append((url, headers))
        body = queue.pop(0)
        return status, json.dumps(body).encode("utf-8")

    return calls, YouTube(KEY, fetch=fetch)


def query(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def test_key_goes_in_header_and_never_in_url():
    calls, yt = fake({"items": [], "pollingIntervalMillis": 5000})
    yt.chat_page("chat1", None)
    url, headers = calls[0]
    assert KEY not in url and headers["X-Goog-Api-Key"] == KEY
    assert "authorDetails" not in url
    assert query(url)["maxResults"] == "2000" and query(url)["part"] == "snippet"
    assert "pageToken" not in query(url)
    assert yt.units_used == 5


def test_chat_page_returns_only_ids_and_times():
    calls, yt = fake({
        "nextPageToken": "n1",
        "pollingIntervalMillis": 4500,
        "items": [
            {"id": "m1", "snippet": {"publishedAt": "2026-12-18T12:00:05Z", "displayMessage": "本文", "type": "textMessageEvent"}},
            {"id": "m2", "snippet": {"publishedAt": "2026-12-18T12:00:06.250+00:00"}},
            {"id": "broken", "snippet": {}},
        ],
    })
    page = yt.chat_page("chat1", "tok")
    assert set(page) == {"items", "next", "wait_s", "offline"}
    assert page["items"][0] == ("m1", datetime(2026, 12, 18, 12, 0, 5, tzinfo=timezone.utc))
    assert [m for m, _ in page["items"]] == ["m1", "m2"]
    assert page["next"] == "n1" and page["wait_s"] == 4.5 and page["offline"] is False
    assert "本文" not in repr(page)
    assert query(calls[0][0])["pageToken"] == "tok"


def test_offline_chat_is_reported():
    _, yt = fake({"items": [], "offlineAt": "2026-12-18T13:00:00Z"})
    assert yt.chat_page("chat1", None)["offline"] is True


def test_api_error_carries_reason_without_key():
    _, yt = fake({"error": {"message": f"key {KEY} bad", "errors": [{"reason": "liveChatEnded"}]}}, status=403)
    with pytest.raises(YtError) as e:
        yt.chat_page("chat1", None)
    assert e.value.reason == "liveChatEnded" and e.value.status == 403
    assert KEY not in str(e.value)
    assert yt.units_used == 5  # 失敗した呼び出しも数える


def test_network_failure_does_not_leak_the_original_message():
    def fetch(url, headers):
        raise OSError(f"proxy said {headers['X-Goog-Api-Key']}")

    yt = YouTube(KEY, fetch=fetch)
    with pytest.raises(YtError) as e:
        yt.chat_page("chat1", None)
    assert e.value.reason == "network" and KEY not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__


def test_broken_body_is_an_error_not_a_crash():
    yt = YouTube(KEY, fetch=lambda url, headers: (502, b"<html>bad gateway</html>"))
    with pytest.raises(YtError) as e:
        yt.chat_page("chat1", None)
    assert e.value.reason == "http502"


def test_channel_uploads_uses_handle_or_id():
    item = {"items": [{"id": "UC1", "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}
    calls, yt = fake(item, item)
    assert yt.channel_uploads("@somebody") == ("UC1", "UU1")
    assert yt.channel_uploads("UC1") == ("UC1", "UU1")
    assert query(calls[0][0])["forHandle"] == "@somebody"
    assert query(calls[1][0])["id"] == "UC1"
    assert yt.units_used == 2


def test_unknown_channel_is_an_error():
    _, yt = fake({"items": []})
    with pytest.raises(YtError) as e:
        yt.channel_uploads("@nobody")
    assert e.value.reason == "channelNotFound"


def test_recent_video_ids():
    calls, yt = fake({"items": [{"contentDetails": {"videoId": "a"}}, {"contentDetails": {"videoId": "b"}}]})
    assert yt.recent_video_ids("UU1", limit=2) == ["a", "b"]
    assert query(calls[0][0]) == {"part": "contentDetails", "playlistId": "UU1", "maxResults": "2"}


def test_live_details_in_batches_of_50():
    one = {"items": [{
        "id": "v1", "snippet": {"channelId": "UC1", "title": "題名"},
        "liveStreamingDetails": {"activeLiveChatId": "c1", "actualStartTime": "2026-12-18T10:00:00Z"},
    }]}
    calls, yt = fake(one, {"items": [{"id": "v60", "snippet": {"channelId": "UC1"}}]})
    out = yt.live_details([f"v{i}" for i in range(60)])
    assert len(calls) == 2 and yt.units_used == 2
    assert out[0] == {
        "video_id": "v1", "channel_id": "UC1", "chat_id": "c1",
        "actual_start": datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc),
        "actual_end": None, "scheduled_start": None,
    }
    assert out[1]["chat_id"] is None and out[1]["actual_start"] is None


def test_no_call_for_empty_id_list():
    calls, yt = fake()
    assert yt.live_details([]) == [] and calls == []


def test_default_fetch_does_not_follow_redirects():
    # リダイレクト先へ、キーのヘッダーを持ったまま行かない
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from chapterlens.ytapi import default_fetch

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(302 if self.path == "/a" else 200)
            if self.path == "/a":
                self.send_header("Location", "/b")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _ = default_fetch(f"http://127.0.0.1:{server.server_port}/a", {"X-Goog-Api-Key": KEY})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 302 and seen == ["/a"]
