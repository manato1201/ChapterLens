import random

from chapterlens.captions import Cue
from chapterlens.clipmatch import coverage, locate


def talk(seed, seconds=1200):
    rng = random.Random(seed)
    return [
        Cue(t, t + 5, " ".join(f"word{rng.randrange(3000)}" for _ in range(8)))
        for t in range(0, seconds, 5)
    ]


def cut(stream, a, b, at=0.0):
    return [
        Cue(c.start_s - a + at, c.end_s - a + at, c.text)
        for c in stream
        if a <= c.start_s < b
    ]


def test_finds_a_segment_cut_from_the_stream():
    stream = talk(1)
    found = locate(stream, cut(stream, 600, 690))
    assert [round(f["start_s"]) for f in found] == [600, 630, 660]
    assert all(f["score"] > 0.9 and f["end_s"] - f["start_s"] == 30 for f in found)


def test_reordered_pieces_are_located_separately():
    stream = talk(2)
    clip = cut(stream, 900, 930) + cut(stream, 300, 330, at=30)
    assert [round(f["start_s"]) for f in locate(stream, clip)] == [900, 300]


def test_unrelated_clip_finds_nothing():
    assert locate(talk(1), talk(99, seconds=90)) == []
    assert locate(talk(1), []) == []
    assert locate([], talk(1, seconds=60)) == []


def test_noisy_captions_still_match():
    stream = talk(3)
    rng = random.Random(0)
    noisy = [
        Cue(
            c.start_s,
            c.end_s,
            " ".join(
                "zzz" + str(rng.randrange(9999)) if rng.random() < 0.2 else w
                for w in c.text.split()
            ),
        )
        for c in cut(stream, 450, 510)
    ]
    assert [round(f["start_s"]) for f in locate(stream, noisy)] == [450, 480]


def test_coverage_is_share_of_found_time_inside_spans():
    found = [{"start_s": 0, "end_s": 30}, {"start_s": 100, "end_s": 130}]
    assert coverage(found, [{"start_s": 0, "end_s": 30}]) == 0.5
    assert coverage(found, []) == 0.0
    assert coverage([], [{"start_s": 0, "end_s": 30}]) is None


def japanese_talk(seed, seconds=1200):
    # つなぎの言葉(どの配信にも出る)が大半で、話の中身の言葉は一部だけ
    rng = random.Random(seed)
    filler = ["これはですね", "ちょっと待ってください", "そうなんですよね", "やっていきたいと思います", "どうしようかな"]
    def word():
        return "".join(chr(rng.randrange(0x30A2, 0x30F3)) for _ in range(4))
    return [Cue(t, t + 5, "、".join(rng.sample(filler, 3) + [word()])) for t in range(0, seconds, 5)]


def test_common_japanese_filler_does_not_make_an_unrelated_clip_match():
    stream = japanese_talk(1)
    assert locate(stream, japanese_talk(2, seconds=90)) == []
    assert [round(f["start_s"]) for f in locate(stream, cut(stream, 600, 690))] == [600, 630, 660]


def test_one_lucky_piece_does_not_make_a_stream_the_source():
    stream = talk(1)
    clip = cut(stream, 600, 630) + [Cue(c.start_s + 30, c.end_s + 30, c.text) for c in talk(99, seconds=90)]
    assert locate(stream, clip) == []  # 4 片のうち 1 片しか合わない
    mostly = cut(stream, 600, 690) + [Cue(c.start_s + 90, c.end_s + 90, c.text) for c in talk(99, seconds=30)]
    assert [round(f["start_s"]) for f in locate(stream, mostly)] == [600, 630, 660]
