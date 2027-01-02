"""Clips of 30 to 60 seconds from a longer video. The pictures here are made-up rows of numbers."""

import math
import os
import random
import sys
import threading

import pytest

from conftest import scan, snapshot
from iksha import highlights, moments, web
from iksha.content import ContentReader
from iksha.footage import LOOK_STAGES
from iksha.media import run_tool
from iksha.providers import LocalProcess
from iksha.stages import Analyzer
from test_media import needs_ffmpeg
from test_review import Client

WIDE = 24
AXES = [[float(i == k) for i in range(WIDE)] for k in range(WIDE)]
SCENES, DULL = AXES[:len(highlights.SCENES)], AXES[len(highlights.SCENES):len(highlights.SCENES) + len(highlights.DULL)]


def video(length, parts, every=4.0, seed=1):
    """A video in which each part (start, end, axis, strength) looks like one scene. Everything else is plain road."""
    noise, at, rows = random.Random(seed), [], []
    t = every / 2
    while t < length:
        row = [noise.gauss(0, 0.05) for _ in range(WIDE)]
        row[-1] += 1
        for start, end, axis, strength in parts:
            if start <= t < end:
                row[axis] += strength
        at.append(t)
        rows.append(highlights._unit(row))
        t += every
    return at, rows


def measured(length, dark=(), quiet=()):
    at = range(0, int(length * 1000), 1000)
    black = [any(a * 1000 <= t <= b * 1000 for a, b in dark) for t in at]
    return {"at": list(at), "duration": length, "brightest": [5 if b else 200 for b in black], "contrast": [5 if b else 190 for b in black],
            "change": [40] * len(at), "detail": [60] * len(at), "sound_state": "measured",
            "sound": {"seconds": 1.0, "levels": [-60 if s in quiet else -20 for s in range(int(length))]}}


def plan(length, parts, look=None, about=None, **more):
    at, rows = video(length, parts, **more)
    return single(at, rows, length, about, look)


def single(at, rows, length, about=None, look=None):
    return highlights.plan([highlights.Video(at, rows, length, look)], SCENES, DULL, about)


def check(result, length):
    """Every second is in exactly one suggestion or one part of the rest."""
    parts = sorted([*result["suggestions"], *result["rest"]], key=lambda p: p["start"])
    assert parts[0]["start"] == pytest.approx(0, abs=0.01) and parts[-1]["end"] == pytest.approx(length, abs=0.01)
    assert all(a["end"] == pytest.approx(b["start"], abs=0.01) for a, b in zip(parts, parts[1:]))
    assert all(30 <= s["end"] - s["start"] <= 60 for s in result["suggestions"])


def inside(result, start, end):
    return [s for s in result["suggestions"] if min(s["end"], end) - max(s["start"], start) >= 20]


def test_half_an_hour_gives_its_best_moments_and_leaves_nothing_out():
    action, view, fun = (300, 345, 0, 1.5), (900, 940, 1, 1.5), (1500, 1550, 2, 1.5)
    result = plan(1800, [action, view, fun])
    check(result, 1800)
    assert len(result["suggestions"]) == 12
    assert all(inside({"suggestions": result["suggestions"][:3]}, *part[:2]) for part in (action, view, fun))
    assert any("may show action" in s["why"] for s in inside(result, *action[:2]))


def test_parts_that_cannot_be_used_are_never_suggested_but_listed():
    result = plan(600, [(100, 200, 0, 2), (300, 340, 1, 1)], measured(600, dark=[(95, 205)]))
    check(result, 600)
    assert not inside(result, 95, 205) and inside(result, 300, 340)
    assert any(p["reason"] == "dark" and p["end"] - p["start"] > 90 for p in result["rest"])
    accident = plan(600, [(100, 160, len(highlights.SCENES), 2), (300, 340, 1, 1)])
    assert not inside(accident, 100, 160)


def test_the_same_scene_again_comes_after_another_scene():
    result = plan(300, [(40, 80, 0, 1.6), (120, 160, 0, 1.6), (220, 260, 1, 1.3)])
    first, second = result["suggestions"]
    assert {bool(inside({"suggestions": [s]}, 220, 260)) for s in (first, second)} == {True, False}


def test_own_words_decide():
    parts = [(40, 80, 0, 1.5), (200, 240, 20, 1.0)]
    first = plan(300, parts, about=AXES[20])["suggestions"][0]
    assert inside({"suggestions": [first]}, 200, 240) and "fits your words" in first["why"]


def test_a_cut_moves_to_a_quiet_second():
    loud = plan(200, [(80, 120, 0, 1.5)], measured(200))["suggestions"][0]
    pause = int(loud["start"]) - 1
    moved = plan(200, [(80, 120, 0, 1.5)], measured(200, quiet=[pause]))["suggestions"][0]
    assert moved["start"] == pause + 0.5 and 30 <= moved["end"] - moved["start"] <= 60


def test_gaps_short_and_very_long_videos():
    at, rows = video(400, [])
    gone = [i for i, t in enumerate(at) if 100 < t < 200]
    at, rows = [t for i, t in enumerate(at) if i not in gone], [r for i, r in enumerate(rows) if i not in gone]
    result = single(at, rows, 400)
    check(result, 400)
    assert any(p["reason"] == "unseen" and p["end"] - p["start"] > 80 for p in result["rest"])
    assert not inside(result, 110, 190)
    short = plan(20, [])
    check(short, 20)
    assert short["suggestions"] == []
    ten_hours = plan(36000, [(18000, 18060, 0, 2)], every=30.0)  # A long video has fewer pictures, 1200 in all.
    check(ten_hours, 36000)
    assert len(ten_hours["suggestions"]) == 12 and inside(ten_hours, 18000, 18060)
    assert not any(p["reason"] == "unseen" for p in ten_hours["rest"])
    one = single([5.0], [AXES[0]], 10)
    check(one, 10)


def test_videos_of_an_event_are_compared_with_each_other():
    """Alone, a dull video would have a best part too. Next to a good one, that part comes last."""
    good, tiny = [(40, 80, 0, 1.6), (150, 190, 1, 1.6)], [(0, 20, 2, 3)]
    videos = [highlights.Video(*video(400, [], seed=2), 400, None), highlights.Video(*video(240, good), 240, measured(240)),
              highlights.Video(*video(20, tiny), 20, None)]
    result = highlights.plan(videos, SCENES, DULL, most=24)
    assert [s["video"] for s in result["suggestions"][:2]] == [1, 1] and result["measured"] is False
    for n, one in enumerate(videos):
        check({k: [p for p in result[k] if p["video"] == n] for k in ("suggestions", "rest")}, one.length)
    assert [p["reason"] for p in result["rest"] if p["video"] == 2] == ["short"]


@needs_ffmpeg
def test_through_the_page(tmp_path, db, state):
    root = tmp_path / "media"
    root.mkdir()
    graph = (";".join(f"color={c}:s=160x90:r=5:d={d},drawgrid=w=20:h=20:color=white,scroll=h=0.01[{n}]"
                     for n, c, d in (("a", "gray", 60), ("b", "red", 45), ("c", "gray", 60))) + ";[a][b][c]concat=n=3")
    run_tool("ffmpeg", ["-nostdin", "-f", "lavfi", "-i", graph, "-g", "10", "-c:v", "mpeg4", str(root / "ride.mp4")])
    before = snapshot(root)
    scan(db, root)
    ContentReader(db).identify_unread()
    weights = tmp_path / "weights"
    weights.write_text("w")
    command = [sys.executable, os.path.join(os.path.dirname(__file__), "colour_model.py")]
    server = web.serve(str(state))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        client = Client(server)
        number = client.get("/api/recordings")["items"][0]["content_id"]
        assert client.get(f"/api/highlights?id={number}")["ready"] is False  # No model.
        (state / "providers.json").write_text(web.json.dumps({"profile": "local", "use": {"picture-search": "eyes"}, "providers": {"eyes": {
            "type": "local", "capability": "picture-search", "revision": "1", "command": command, "weights": str(weights)}}}))
        assert "not seen" in client.get(f"/api/highlights?id={number}")["reason"]
        provider = server.model("picture-search")
        assert isinstance(provider, LocalProcess)
        Analyzer(db, [*moments.stages(provider), LOOK_STAGES[-1]]).run()
        result = client.get(f"/api/highlights?id={number}&about=red")
        check(result, result["duration"])
        assert result["measured"] and inside(result, 60, 105) and math.isclose(result["duration"], 165, abs_tol=1)
        event = client.get("/api/library")["events"][0]
        whole = client.get(f"/api/highlights/event?year={event['year']}&event={event['event'].replace(' ', '%20')}&about=red")
        assert whole["videos"] == 1 and whole["names"] == {str(number): "ride.mp4"} and inside(whole, 60, 105)
        assert client.send("GET", "/api/highlights/event?year=1&event=none")[0].status == 404
        assert client.send("GET", "/api/highlights?id=999")[0].status == 404
        assert client.get("/api/clips")["items"] == [] and snapshot(root) == before  # A suggestion saves nothing.
    finally:
        server.shutdown()
        server.close()
