"""YouTube Data API v3 の最小クライアント(配信中のチャット件数の記録に使う呼び出しだけ)。

API キーは URL に入れず、ヘッダー X-Goog-Api-Key で送る。エラー文・例外の連鎖にも出さない。
チャットは**時刻とメッセージ ID だけ**を返す(本文・投稿者は取り出さない。ID は重複を除くためで、保存しない)。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime
from typing import Callable
from urllib.parse import urlencode

API_BASE = "https://www.googleapis.com/youtube/v3/"
CHAT_PAGE_SIZE = 2000
TIMEOUT_S = 20.0
MAX_BODY = 8 * 1024 * 1024
COST = {"liveChat/messages": 5, "videos": 1, "playlistItems": 1, "channels": 1}  # 公式の消費量(単位)

Fetch = Callable[[str, dict], tuple[int, bytes]]


class YtError(Exception):
    def __init__(self, reason: str, status: int = 0):
        super().__init__(f"YouTube API: {reason}" + (f"(HTTP {status})" if status else ""))
        self.reason = reason
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def default_fetch(url: str, headers: dict) -> tuple[int, bytes]:
    try:
        with _OPENER.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT_S) as res:
            return res.status, res.read(MAX_BODY)
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read(MAX_BODY)


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else None


class YouTube:
    def __init__(self, key: str, fetch: Fetch | None = None):
        self._key = key
        self._fetch = fetch or default_fetch
        self.units_used = 0

    def _get(self, path: str, params: dict) -> dict:
        self.units_used += COST[path]
        url = API_BASE + path + "?" + urlencode(params)
        try:
            status, body = self._fetch(url, {"X-Goog-Api-Key": self._key, "Accept": "application/json"})
        except Exception:  # 元の例外の文には、何が入るか分からないので引き継がない
            raise YtError("network") from None
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            data = None
        if status != 200 or not isinstance(data, dict):
            try:
                reason = str(data["error"]["errors"][0]["reason"])
            except (KeyError, IndexError, TypeError):
                reason = f"http{status}"
            raise YtError(reason, status)
        return data

    def channel_uploads(self, handle_or_id: str) -> tuple[str, str]:
        key = "forHandle" if handle_or_id.startswith("@") else "id"
        items = self._get("channels", {"part": "contentDetails", key: handle_or_id}).get("items") or []
        if not items:
            raise YtError("channelNotFound")
        return items[0]["id"], items[0]["contentDetails"]["relatedPlaylists"]["uploads"]

    def recent_video_ids(self, playlist_id: str, limit: int = 5) -> list[str]:
        data = self._get("playlistItems", {"part": "contentDetails", "playlistId": playlist_id, "maxResults": limit})
        return [item["contentDetails"]["videoId"] for item in data.get("items", [])]

    def live_details(self, video_ids: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(video_ids), 50):
            data = self._get("videos", {"part": "snippet,liveStreamingDetails", "id": ",".join(video_ids[i : i + 50])})
            for item in data.get("items", []):
                live = item.get("liveStreamingDetails") or {}
                out.append({
                    "video_id": item["id"],
                    "channel_id": (item.get("snippet") or {}).get("channelId", ""),
                    "chat_id": live.get("activeLiveChatId"),
                    "actual_start": _time(live.get("actualStartTime")),
                    "actual_end": _time(live.get("actualEndTime")),
                    "scheduled_start": _time(live.get("scheduledStartTime")),
                })
        return out

    def chat_page(self, chat_id: str, page_token: str | None) -> dict:
        params = {"liveChatId": chat_id, "part": "snippet", "maxResults": CHAT_PAGE_SIZE}
        if page_token:
            params["pageToken"] = page_token
        data = self._get("liveChat/messages", params)
        items = []
        for item in data.get("items", []):
            at = _time((item.get("snippet") or {}).get("publishedAt"))
            if item.get("id") and at:
                items.append((item["id"], at))
        return {
            "items": items,
            "next": data.get("nextPageToken"),
            "wait_s": data.get("pollingIntervalMillis", 0) / 1000.0,
            "offline": bool(data.get("offlineAt")),
        }
