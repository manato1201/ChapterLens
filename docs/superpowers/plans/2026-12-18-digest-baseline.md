# CH7 ダイジェストの基準の測定 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** いまのダイジェスト(CH4・字幕だけ)が 5 本の配信でどの程度当たるかを、均等割りと比べて数字にする。

**Architecture:** 区間を作る所は既存の `select_digest` をそのまま使う。足すのは、採点用の 1 枚の HTML と集計、切り抜きの位置の突き合わせ、CLI だけ。

**Tech Stack:** Python 3.12(標準ライブラリだけ)/ pytest。

**Spec:** [../specs/2026-12-18-follow-and-digest-design.md](../specs/2026-12-18-follow-and-digest-design.md) §5・§7

## Global Constraints
- 依存を足さない。`digest.py` の採点は**変えない**(基準を測るため)。
- 目標の長さは既定 **15 分**。`ratio = 目標の秒 ÷ 動画の秒`(上限 1)。
- 字幕と採点の結果は `engine/results/digest-eval/`(git の対象外)に置く。**公開リポジトリに、動画 ID・字幕・採点を入れない**。
- 採点の画面では、**どちらの方法の区間かを見せない**。
- HTML は 1 ファイルで、外部の読み込みをしない。字幕や題名は**必ずエスケープする**。
- commit は本人の指示があるときだけ。`Co-Authored-By` を付けない。

## Review Focus
- **自動字幕が崩れている**(ゲーム音・叫び): 区間が作れない・短すぎる動画で、空の採点表ではなく理由を出すこと。
- **5 時間超の動画**: 章の数が予算の枠より多くても、指定の長さの ±20% に収まること。
- **採点の途中で閉じた**: 途中の結果が残り、未採点を「価値なし」と数えないこと。
- **切り抜きが順番を入れ替えている・一部だけ使っている**: 30 秒ごとに別々に探し、見つからない部分は数えないこと。
- **切り抜きが別の配信のもの**: 低い一致を正解にせず、「見つからない」と言うこと。

---

### Task 1: 区間と採点表

**Files:** Create `engine/src/chapterlens/review.py` / Test `engine/tests/test_review.py`

**Interfaces (Produces):**
```python
def uniform_spans(duration_s: float, target_s: float, piece_s: float = 45.0) -> list[dict]   # 等間隔の区間 {start_s,end_s}
def build_items(methods: dict[str, list[dict]]) -> list[dict]     # 重なる区間を 1 項目にまとめる {id,start_s,end_s}。順は時刻順
def render_html(video_id: str, items: list[dict], payload: dict) -> str
def score(methods: dict[str, list[dict]], items: list[dict], answers: dict[str, bool]) -> dict
    # 方法ごとに {"precision": 価値ありと重なる秒 ÷ 採点済みと重なる秒, "rated_s", "total_s"}
```
採点表: 項目ごとに、時刻・`https://youtu.be/<id>?t=<開始の秒>` のリンク・「見る価値あり / なし」。選ぶたびに `localStorage` に保存。「結果をコピー」で `{"video_id", "answers": {項目の id: bool}}` の JSON。方法の名前は HTML に書かない。

- [ ] **Step 1: 失敗するテストを書く**
```python
def test_uniform_spans_match_the_target_length():
    spans = uniform_spans(19680, 900)
    assert 850 <= sum(s["end_s"] - s["start_s"] for s in spans) <= 950
def test_overlapping_spans_become_one_item(): ...
def test_unrated_items_are_excluded_from_precision():
    r = score(methods, items, {"i1": True})            # 残りは未採点
    assert r["ch4"]["rated_s"] < r["ch4"]["total_s"] and r["ch4"]["precision"] == 1.0
def test_html_hides_method_names_and_escapes(): assert "ch4" not in html and "<script>x" not in html
def test_ch4_stays_within_20_percent_of_target_for_long_video():
    # synth の長い動画(章が多い)で select_digest(ratio=target/duration) の合計が 720〜1080 秒
```
最後のテストが落ちたら、`digest.py` は変えず、**設計書に「長い動画では指定の長さを超える」と数字を書いて、テストを実測値の範囲にする**(直すのは CH9)。

- [ ] **Step 2:** `uv run pytest tests/test_review.py -q` → 失敗 → **Step 3:** 実装 → **Step 4:** PASS → **Step 5:** commit(指示があれば)

### Task 2: 切り抜きの位置を探す

**Files:** Create `engine/src/chapterlens/clipmatch.py` / Test `engine/tests/test_clipmatch.py`

**Interfaces:** Consumes `captions.Cue`, `text.tokens`。Produces:
```python
def locate(stream: list[Cue], clip: list[Cue], window_s: float = 30.0, min_score: float = 0.35) -> list[dict]
    # クリップを window_s ごとに分け、配信の中で最も似た位置 {start_s,end_s,score}。min_score 未満は捨てる
def coverage(found: list[dict], spans: list[dict]) -> float | None   # 見つけた時間のうち、spans と重なる割合。found が空なら None
```
似ている度合いは、語(`tokens`)の集まりの余弦。同じ長さの窓を、字幕の開始時刻ごとにずらして比べる。

- [ ] **Step 1: 失敗するテストを書く**
```python
def test_finds_a_segment_cut_from_the_stream(): assert abs(found[0]["start_s"] - 600) <= 10
def test_reordered_pieces_are_located_separately(): ...
def test_unrelated_clip_finds_nothing(): assert locate(stream, other) == []
def test_coverage_is_none_when_nothing_found(): assert coverage([], spans) is None
def test_noisy_captions_still_match():       # クリップの字の 2 割を置き換えても、位置が合う
```
- [ ] **Step 2:** 失敗を確認 → **Step 3:** 実装 → **Step 4:** PASS → **Step 5:** commit(指示があれば)

### Task 3: CLI と、5 本の測定

**Files:** Create `engine/src/chapterlens/cli_review.py` / Modify `engine/src/chapterlens/cli.py`・`engine/README.md` / Test `engine/tests/test_cli_review.py`

**コマンド:**
- `review make <字幕> --video-id ID --target-minutes 15 --out DIR` → `DIR/<ID>.html` と `DIR/<ID>.json`(方法ごとの区間。採点表には含めない)
- `review score <DIR/ID.json> <結果.json>` → 方法ごとの当たり率
- `review clips <配信の字幕> <切り抜きの字幕...> --review DIR/ID.json` → 方法ごとの収録率

- [ ] **Step 1: 失敗するテストを書く**: `make` で 2 つのファイルができる / 字幕が空なら終了コード 1 と理由 / `score` が表を出す / 別の動画の結果を渡すと終了コード 1
- [ ] **Step 2:** 失敗を確認 → **Step 3:** 実装(章の境界は `cli_tools._load` と同じ方法)→ **Step 4:** `uv run pytest -q` が全部 PASS
- [ ] **Step 5: 字幕を集める。** 5 本の URL は本人が指定したもの(`engine/results/digest-eval/videos.txt` に置く)。CH0 の評価データと同じく、視聴ページの**文字起こしパネル**から読み、`engine/results/digest-eval/captions/<ID>.json3` に保存する。**ページを開くと視聴履歴に残ることがあるので、始める前に本人に確認する。** `git status` に出ないことを確かめる。
- [ ] **Step 6: 採点表を作る。** 5 本ぶんの `review make`。本人が採点する(1 本 30 分以内。2 つの方法の区間をまとめたもの)。
- [ ] **Step 7: 切り抜きがあれば測る。** 本人が URL を渡した分だけ、同じ方法で字幕を集めて `review clips`。位置が合ったかを 3 か所、動画で確かめる。
- [ ] **Step 8: 結果を書く。** 設計書に、当たり率と収録率の表(**動画は V1〜V5 と書く**)と、次に進むかの判断を足す。**CH4 の当たり率が均等割りと変わらなければ**、CH8 の信号を先に進める根拠になる。**CH4 で十分なら、CH8 以降は作らない**(設計書 §7)。
- [ ] **Step 9:** commit(指示があれば)「ダイジェストの採点と切り抜きの突き合わせを足し、基準を記録する」
