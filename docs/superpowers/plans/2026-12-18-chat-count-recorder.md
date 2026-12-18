# 配信中のチャット件数の記録 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 指定した YouTube チャンネルの配信中に、チャットの件数を 30 秒ごとに数えて手元に残す(本文は残さない)。

**Architecture:** エンジン(標準ライブラリだけ)に、API クライアント・件数の保存・記録の繰り返し・CLI の 4 つを足す。時計と通信は差し込めるようにして、テストは通信なしで行う。

**Tech Stack:** Python 3.12 / urllib / pytest / YouTube Data API v3(API キー)。

**Spec:** [../specs/2026-12-18-follow-and-digest-design.md](../specs/2026-12-18-follow-and-digest-design.md) §4.1.1・§6

## 規約の懸念(2026-12-18 に本文を読んで判明。**本人の了承があるまで着手しない**)
- [YouTube API Services Developer Policies](https://developers.google.com/youtube/terms/developer-policies) **III.E.4.h** は、API のデータから新しい指標を作ることを禁じている。**チャット件数の集計は、これに当たりうる。**
- 例外(III.L)は、申請して監査を受けた分析用途の開発者だけが対象で、個人用の例外は見当たらない。違反すると、API の割当の削減や利用停止がありうる。
- III.A.2 は、プライバシー方針の公開と同意も求めている。保存 30 日以内(III.E.4.d)は、この計画の設定で満たす。
- 同じ懸念は、CH8 の「コメントの時刻と件数」にも当てはまる。CH7(字幕だけ)には当てはまらない。
- これは条文の読み取りで、法的な判断ではない。

## Global Constraints
- `engine/pyproject.toml` の `dependencies = []` を保つ(依存を足さない)。
- API キーは環境変数 `CHAPTERLENS_YT_KEY`(`--key-env` で変更可)。**URL に入れず、ヘッダー `X-Goog-Api-Key` で送る**。ログ・エラー文・保存ファイルに出さない。
- 保存するのは**件数と時刻だけ**。本文・投稿者名・メッセージ ID を保存しない。`part` に `authorDetails` を指定しない。
- 保存先は `default_home() / "chat"`(`server.py:65`)。**30 日を過ぎた記録は削除**。
- 1 枠は **30 秒**。`maxResults=2000`。問い合わせ間隔は `max(pollingIntervalMillis, 30 秒)`。
- 消費量: `liveChatMessages.list`=5、`videos.list`・`playlistItems.list`・`channels.list`=1。1 日の上限は既定 **8000 単位**(公式の枠は 10,000)。`search.list` は使わない。
- commit は**本人の指示があるときだけ**。`Co-Authored-By` を付けない。
- テスト: `cd engine; uv run pytest -q`(着手前 447 passed, 2 skipped)。

## Review Focus
- **配信の途中から記録を始めた**: 開始前の区間は「0 件」ではなく「記録なし(gap)」になること。
- **PC のスリープや回線断**: 再開後に続け、切れていた時間が gap に残ること。同じメッセージを二重に数えないこと。
- **予定枠・プレミア公開・チャット無効の配信**: 落ちずに飛ばし、理由を `status` で言えること。
- **同時に複数の配信**: それぞれの間隔で回り、1 日の上限を超える前に止まること。
- **アーカイブの再生位置とのずれ**: 配信後に冒頭が切られると秒がずれる。`actual_start` を保存し、後で補正できること。

---

### Task 1: API クライアント

**Files:** Create `engine/src/chapterlens/ytapi.py` / Test `engine/tests/test_ytapi.py`

**Interfaces (Produces):**
```python
class YtError(Exception):  # reason: str(API の errors[0].reason、通信失敗は "network")
    def __init__(self, reason: str, status: int = 0): ...
class YouTube:
    def __init__(self, key: str, fetch: Callable[[str, dict[str, str]], tuple[int, bytes]] | None = None): ...
    units_used: int  # 呼んだ分の単位の合計(失敗した呼び出しも数える)
    def channel_uploads(self, handle_or_id: str) -> tuple[str, str]   # (channel_id, uploads_playlist_id)
    def recent_video_ids(self, playlist_id: str, limit: int = 5) -> list[str]
    def live_details(self, video_ids: list[str]) -> list[dict]        # {"video_id","channel_id","chat_id"|None,"actual_start"|None,"actual_end"|None,"scheduled_start"|None}
    def chat_page(self, chat_id: str, page_token: str | None) -> dict # {"items":[(message_id, published_at: datetime)], "next": str|None, "wait_s": float, "offline": bool}
```

- [ ] **Step 1: 失敗するテストを書く**(偽の `fetch` が URL とヘッダーを記録する)
```python
def test_key_goes_in_header_and_never_in_url():
    calls, yt = fake_youtube({"items": [], "pollingIntervalMillis": 5000}, key="SECRET-KEY")
    yt.chat_page("chat1", None)
    url, headers = calls[0]
    assert "SECRET-KEY" not in url and headers["X-Goog-Api-Key"] == "SECRET-KEY"
    assert "authorDetails" not in url and "maxResults=2000" in url
    assert yt.units_used == 5

def test_api_error_carries_reason_without_key():
    _, yt = fake_youtube({"error": {"errors": [{"reason": "liveChatEnded"}]}}, status=403, key="SECRET-KEY")
    with pytest.raises(YtError) as e:
        yt.chat_page("chat1", None)
    assert e.value.reason == "liveChatEnded" and "SECRET-KEY" not in str(e.value)

def test_chat_page_returns_only_ids_and_times():
    # 本文つきの応答を渡しても、戻り値に本文が無い
    assert set(page) == {"items", "next", "wait_s", "offline"}
    assert page["items"][0] == ("m1", datetime(2026, 12, 18, 12, 0, 5, tzinfo=timezone.utc))
```
- [ ] **Step 2:** `uv run pytest tests/test_ytapi.py -q` → 失敗(モジュールが無い)
- [ ] **Step 3: 実装する。** `channel_uploads` は `@` で始まれば `forHandle`、それ以外は `id`。見つからなければ `YtError("channelNotFound")`。`live_details` は 50 件ずつ。通信の例外は `YtError("network")`(元の例外の文は入れない)。
- [ ] **Step 4:** 同じコマンド → PASS
- [ ] **Step 5: commit**(指示があれば)「YouTube API の最小クライアントを足す」

### Task 2: 件数の保存

**Files:** Create `engine/src/chapterlens/chatlog.py` / Test `engine/tests/test_chatlog.py`

**Interfaces (Produces):**
```python
BUCKET_S = 30
class ChatLog:
    def __init__(self, video_id: str, channel_id: str, actual_start: datetime): ...
    def add(self, published_at: datetime) -> None          # 開始前の時刻は数えない
    def add_gap(self, from_s: float, to_s: float) -> None  # 重なる gap はまとめる
    def counts(self) -> list[int | None]                   # 枠ごとの件数。gap にかかる枠は None
    def save(self, root: Path) -> Path                     # root/<video_id>.json。一時ファイル→置き換え
    @classmethod
    def load(cls, path: Path) -> "ChatLog"
def purge_old(root: Path, now: datetime, days: int = 30) -> int   # fetched_at が古いファイルを消して件数を返す
```
保存の形: `{"schema":"chapterlens/chatcounts@1","video_id","channel_id","bucket_s":30,"actual_start","buckets":{"<番号>":件数},"gaps":[[from,to]],"complete":bool,"last_at","fetched_at"}`

- [ ] **Step 1: 失敗するテストを書く**
```python
def test_counts_bucket_by_30s_and_marks_gaps_as_none():
    log = ChatLog("v", "c", T0)
    log.add_gap(0, 60); log.add(T0 + s(61)); log.add(T0 + s(89)); log.add(T0 + s(125))
    assert log.counts() == [None, None, 2, 0, 1]

def test_saved_file_has_only_counts_and_times(tmp_path):
    keys = set(json.loads(log.save(tmp_path).read_text("utf-8")))
    assert keys == {"schema","video_id","channel_id","bucket_s","actual_start","buckets","gaps","complete","last_at","fetched_at"}

def test_purge_removes_only_files_older_than_30_days(tmp_path): ...  # 31 日前は消え、29 日前は残る。channels.json と quota.json は対象外
def test_video_id_with_path_characters_is_rejected(tmp_path): ...    # "../x" は ValueError
```
- [ ] **Step 2:** 失敗を確認 → **Step 3:** 実装(`video_id` は `[A-Za-z0-9_-]{6,20}` だけ)→ **Step 4:** PASS → **Step 5:** commit(指示があれば)

### Task 3: 1 本の配信を記録する

**Files:** Create `engine/src/chapterlens/chatrec.py` / Test `engine/tests/test_chatrec.py`

**Interfaces:** Consumes `YouTube.chat_page`, `ChatLog`。Produces:
```python
class Session:
    def __init__(self, yt, details: dict, log: ChatLog, now: datetime, *, min_wait_s: float = 30): ...
    next_at: datetime
    done: bool
    reason: str      # "" | "ended" | "disabled" | "quota" | "error:<reason>"
    def step(self, now: datetime) -> None   # 1 回だけ問い合わせて、次の時刻を決める
```
規則: **開始〜参加の時刻は gap**(初回の応答に過去分が入っていても、その枠は記録なし)。**記録の再開**(同じ動画の保存がある)では、`last_at` 以前の時刻のメッセージを数えず、`last_at`〜再開を gap にする。重複は直近の message_id の集合で除く(保存しない)。`offline` か `liveChatEnded`/`liveChatNotFound` → `ended`。`liveChatDisabled` → `disabled`。`pageTokenInvalid` → token を捨てて続け、間を gap。`rateLimitExceeded` と `network` → 間隔を倍(最大 300 秒)にして、切れた間を gap。`quotaExceeded` → `quota`。予定より `wait_s + 60 秒` 以上遅れて呼ばれたら(スリープ)、間を gap。返った件数が 2000 に達したら、その間を gap(取りこぼしの疑い)。

- [ ] **Step 1: 失敗するテストを書く**(偽の `yt` が用意した応答を順に返す)
```python
def test_waits_at_least_30_seconds_even_if_api_says_5(): assert (session.next_at - now).total_seconds() == 30
def test_same_message_in_two_pages_is_counted_once(): assert sum(c or 0 for c in log.counts()) == 1
def test_join_midway_leaves_gap_before_first_poll(): assert log.counts()[:4] == [None]*4
def test_sleep_longer_than_expected_becomes_gap(): ...   # 10 分後に step → 間の枠が None
def test_ended_and_disabled_finish_without_exception(): assert (session.done, session.reason) == (True, "ended")
def test_network_error_backs_off_and_caps_at_300s(): ...
def test_resume_does_not_recount_messages_before_last_at(): ...  # 読み直した記録に、同じ応答をもう一度渡しても件数が増えない
```
- [ ] **Step 2:** 失敗を確認 → **Step 3:** 実装 → **Step 4:** PASS → **Step 5:** commit(指示があれば)

### Task 4: チャンネルを見張る

**Files:** Modify `engine/src/chapterlens/chatrec.py` / Test `engine/tests/test_chatrec_watch.py`

**Interfaces (Produces):**
```python
class Quota:  # root/quota.json。日付は UTC-8(公式は太平洋時間の 0 時に戻る。夏時間の 1 時間のずれは許す)
    def __init__(self, root: Path, limit: int = 8000): ...
    def add(self, units: int, now: datetime) -> None
    def allows(self, units: int, now: datetime) -> bool
class Watcher:
    def __init__(self, yt, root: Path, channels: list[str], quota: Quota, *, discover_every_s: float = 300): ...
    def tick(self, now: datetime) -> datetime          # 期限の来た処理を行い、次に起きる時刻を返す
    def status(self) -> list[dict]                     # {"video_id","channel","state","reason"}
def run(watcher, clock=..., sleep=...) -> None          # Ctrl+C で全部保存して終わる。10 枠ごとと終了時に保存
```
- [ ] **Step 1: 失敗するテストを書く**
```python
def test_starts_one_session_per_live_video_and_skips_upcoming_and_vod(): assert [x["video_id"] for x in w.status()] == ["live1"]
def test_discovery_runs_every_300s_not_every_tick(): ...
def test_stops_before_exceeding_daily_limit():       # limit=12 → 上限を超える呼び出しをせず、state="quota"
    assert yt.units_used <= 12
def test_channel_error_does_not_stop_other_channels(): ...
def test_two_sessions_keep_their_own_schedule(): ...
def test_purge_runs_once_a_day(): ...
```
- [ ] **Step 2:** 失敗を確認 → **Step 3:** 実装 → **Step 4:** PASS → **Step 5:** commit(指示があれば)

### Task 5: CLI・説明・本物での確認

**Files:** Create `engine/src/chapterlens/cli_chat.py` / Modify `engine/src/chapterlens/cli.py`(`cli_tools.register(sub)` の隣で登録)・`engine/README.md` / Test `engine/tests/test_cli_chat.py`

**コマンド:** `chat add <@handle|channel id>` / `chat remove` / `chat list` / `chat watch [--limit 8000] [--key-env NAME]` / `chat record <video id> [--interval 30] [--out DIR]` / `chat show <video id>`(件数の多い 30 秒を上位 10、時刻つきで表示)

- [ ] **Step 1: 失敗するテストを書く**: `add`→`list` に出る・同じものは 1 回だけ / キーが無いと終了コード 1 で、環境変数の名前を言う / `show` は gap を「記録なし」と出し、0 件と区別する
- [ ] **Step 2:** 失敗を確認 → **Step 3:** 実装(チャンネルは `default_home()/"chat"/"channels.json"`)→ **Step 4:** `uv run pytest -q` が全部 PASS
- [ ] **Step 5: 本物での確認**(本人が API キーを `CHAPTERLENS_YT_KEY` に入れた後)
  1. `uv run chapterlens chat record <配信中の動画 ID>` を 5 分。`chat show` に件数が出る。保存ファイルに本文と名前が無いことを目で確かめる。
  2. **取りこぼしの確認**: 同じ配信を、`--interval 10` と `--interval 30`(`--out` で保存先を分ける)で同時に 10 分記録し、合計の差が **5% 以内**か。超えたら、間隔を縮めるか `streamList` を検討し、設計書に結果を書く。
  3. `chat watch` で、配信の始まりを自動で拾えるか(アップロード一覧に配信中の枠が出るかは、公式に記載がない)。拾えなければ、`chat record` を手で使う形にして、設計書に書く。
- [ ] **Step 6:** commit(指示があれば)「配信中のチャット件数を記録する `chat` コマンドを足す」

**この計画に入れないもの**: PC の起動時に自動で動かす設定(常駐の設定は、本人に確認してから別に行う)・拡張の画面・ダイジェストの採点への組み込み(CH8)。
