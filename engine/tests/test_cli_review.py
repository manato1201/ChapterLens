import json

import pytest
from synth import make_video

from chapterlens.cli import main

VID = "abcDEF12345"


def write_captions(path, cues):
    events = [{"tStartMs": int(c.start_s * 1000), "dDurationMs": int((c.end_s - c.start_s) * 1000), "segs": [{"utf8": c.text}]} for c in cues]
    path.write_text(json.dumps({"events": events}), encoding="utf-8")
    return str(path)


@pytest.fixture
def made(tmp_path, capsys):
    cues, _, _ = make_video([300, 420, 240, 360], lang="en", seed=3)
    captions = write_captions(tmp_path / "stream.json3", cues)
    assert main(["review", "make", captions, "--video-id", VID, "--target-minutes", "3", "--out", str(tmp_path / "out")]) == 0
    capsys.readouterr()
    return tmp_path, captions, cues


def test_make_writes_a_sheet_and_the_spans(made):
    tmp_path, _, _ = made
    data = json.loads((tmp_path / "out" / f"{VID}.json").read_text("utf-8"))
    assert set(data["methods"]) == {"ch4", "random"} and data["video_id"] == VID and data["items"]
    html = (tmp_path / "out" / f"{VID}.html").read_text("utf-8")
    assert "ch4" not in html and data["items"][0]["id"] in html


def test_make_with_empty_captions_says_why(tmp_path, capsys):
    captions = write_captions(tmp_path / "empty.json3", [])
    assert main(["review", "make", captions, "--video-id", VID, "--out", str(tmp_path)]) == 1
    assert "字幕が空" in capsys.readouterr().err
    assert not (tmp_path / f"{VID}.html").exists()


def test_score_shows_each_method_and_the_unrated_rest(made, capsys):
    tmp_path, _, _ = made
    sheet = tmp_path / "out" / f"{VID}.json"
    items = json.loads(sheet.read_text("utf-8"))["items"]
    answers = tmp_path / "a.json"
    answers.write_text(json.dumps({"video_id": VID, "answers": {items[0]["id"]: True}}), encoding="utf-8")
    assert main(["review", "score", str(sheet), str(answers)]) == 0
    out = capsys.readouterr().out
    assert "ch4" in out and "random" in out and f"採点 1 / {len(items)}" in out


def test_score_rejects_answers_for_another_video(made, capsys):
    tmp_path, _, _ = made
    answers = tmp_path / "a.json"
    answers.write_text(json.dumps({"video_id": "zzzzzz99999", "answers": {}}), encoding="utf-8")
    assert main(["review", "score", str(tmp_path / "out" / f"{VID}.json"), str(answers)]) == 1
    assert "別の動画" in capsys.readouterr().err


def test_clips_reports_coverage_and_positions_to_check(made, capsys):
    tmp_path, captions, cues = made
    part = [c for c in cues if 320 <= c.start_s < 380]
    clip = write_captions(tmp_path / "clip.json3", part)
    other, _, _ = make_video([90], lang="ja", seed=8)
    unrelated = write_captions(tmp_path / "other.json3", other)
    assert main(["review", "clips", captions, clip, unrelated, "--review", str(tmp_path / "out" / f"{VID}.json")]) == 0
    out = capsys.readouterr().out
    assert f"https://youtu.be/{VID}?t=" in out and "収録率" in out and "ch4" in out
    assert "other.json3: 見つかりません" in out


def test_missing_files_are_errors_not_tracebacks(tmp_path, capsys):
    assert main(["review", "score", str(tmp_path / "no.json"), str(tmp_path / "no.json")]) == 1
    assert "エラー" in capsys.readouterr().err


def test_make_samples_the_spans_and_the_score_reads_the_sample(made, capsys):
    tmp_path, captions, _ = made
    out = tmp_path / "small"
    assert main(["review", "make", captions, "--video-id", VID, "--target-minutes", "3", "--per-method", "4", "--out", str(out)]) == 0
    capsys.readouterr()
    data = json.loads((out / f"{VID}.json").read_text("utf-8"))
    assert {k: len(v) for k, v in data["sample"].items()} == {"ch4": 4, "random": 4}
    assert all(len(data["methods"][k]) >= 4 for k in data["methods"]) and len(data["items"]) <= 8
    answers = tmp_path / "b.json"
    answers.write_text(json.dumps({"video_id": VID, "answers": {i["id"]: False for i in data["items"]}}), encoding="utf-8")
    assert main(["review", "score", str(out / f"{VID}.json"), str(answers)]) == 0
    assert f"採点 {len(data['items'])} / {len(data['items'])}" in capsys.readouterr().out
