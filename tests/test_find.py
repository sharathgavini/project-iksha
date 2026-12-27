"""Find files by words and moments by what they show. The model in these tests knows three colours only."""

import json
import math
import os
import random
import struct
import sys
import threading
import urllib.parse
from pathlib import Path

import pytest

from conftest import scan, snapshot
from iksha import clips, find, library, moments, providers, web
from iksha.columns import Block
from iksha.content import ContentReader
from iksha.jobs import Job
from iksha.moments import FULL
from iksha.media import DATE_STAGES, run_tool
from iksha.providers import PictureRequest, Unavailable, ask, load_settings
from iksha.stages import Analyzer, StageError
from test_media import needs_ffmpeg
from test_review import Client

MODEL = [sys.executable, str(Path(__file__).with_name("colour_model.py"))]
VIDEOS = {  # Path: colours of four seconds each.
    "Cycling/Rain Ride/DJI_20260412071500_0001.mp4": ("red", "blue", "red"),
    "Cycling/Track day/ride2.mp4": ("green", "green"),
    "Family/Birthday/party.mp4": ("blue",),
}


@pytest.fixture(scope="session")
def colours(tmp_path_factory):
    root = tmp_path_factory.mktemp("colours").resolve() / "Library"
    for name, parts in VIDEOS.items():
        (root / name).parent.mkdir(parents=True)
        inputs = [a for c in parts for a in ("-f", "lavfi", "-t", "4", "-i", f"color={c}:s=320x240:r=10")]
        run_tool("ffmpeg", ["-nostdin", *inputs, "-filter_complex", f"concat=n={len(parts)}", "-c:v", "mpeg4", "-g", "5",
                            "-pix_fmt", "yuv420p", str(root / name)])
    return root


def select_model(state, command=MODEL, **changes):
    weights = Path(state) / "colours.weights"
    weights.write_text("three colours")
    entry = {"type": "local", "capability": "picture-search", "revision": "1", "command": command, "weights": str(weights)}
    (Path(state) / providers.SETTINGS_FILE).write_text(json.dumps(
        {"profile": "local", "use": {"picture-search": "colours"}, "providers": {"colours": {**entry, **changes}}}))


def catalogued(db, root):
    scan(db, root)
    ContentReader(db).identify_unread()
    Analyzer(db, DATE_STAGES).run()
    return find.build(db, library.build(db))


def names(entries):
    return sorted(os.path.basename(e["path"]) for e in entries)


# Words

def test_words_ignore_case_accents_plurals_and_fillers():
    assert find.plain("RainRide_01 (Café).MP4") == "rain ride 01 cafe mp4"
    assert find.words("Show me the group rides from behind in rain") == ["group", "ride", "behind", "rain"]
    assert find.words("of the") == [] and find.words("glass") == ["glass"]


def test_words_in_scripts_with_vowel_signs_stay_whole():
    assert len(find.words("बारिश में")) == 2 and find.words("हिन्दी।") == [find.plain("हिन्दी")]
    assert len(find.words("ฝนตกที่นี่")) == 1 and find.plain("कि") != find.plain("की")
    assert find.plain("क्\u200dष") == find.plain("क्ष")  # An invisible sign that only changes how letters are drawn.
    assert find.plain("Café") == find.plain("Cafe\u0301") == "cafe" and find.plain("Ärger_Straße") == "arger strasse"
    assert find.plain("مُحَمَّد") == find.plain("محمد") and find.plain("שָׁלוֹם־עולם") == "שלום עולם"  # These signs are often left out.


@needs_ffmpeg
def test_files_are_found_by_folder_date_camera_and_label(colours, db):
    index = catalogued(db, colours)
    [rain] = [i for i, e in index["entries"].items() if "Rain" in e["path"]]

    def files(text, **filters):
        return names(find.search(index, text, find.allowed(index, **filters))["files"])
    dji, ride, party = "DJI_20260412071500_0001.mp4", "ride2.mp4", "party.mp4"
    assert files("rain rides") == [dji] and files("CYCLING") == [dji, ride]
    assert files("april 2026") == [dji] and files("birthday video") == [party]
    assert files("Library") == []  # The added folder itself says nothing about a file.
    assert files("", folder="cycling") == [dji, ride] and files("ride", folder="track") == [ride]
    assert files("", year="2026") == [dji] and files("cycling", kind="photo") == []

    some = find.search(index, "birthday helicopter")
    assert (names(some["files"]), some["missing"], some["partial"]) == ([party], ["helicopter"], True)
    assert find.search(index, "helicopter")["total"] == 0
    assert find.search(index, "the")["files"] == []

    clips.save(db, rain, 1, 3, ["rear view", "group"], "wet road")
    index = find.build(db, library.build(db))
    found = find.search(index, "group rain from the rear")
    assert [(c["start"], c["end"], c["file"]["content_id"]) for c in found["clips"]] == [(1, 3, rain)] and not found["partial"]
    assert find.search(index, "rain")["clips"] == []  # Only its folder matches, so the file is enough.
    assert names(find.search(index, "rain")["files"]) == [dji]


# Pictures

@needs_ffmpeg
def test_moments_are_found_by_what_they_show(colours, state, db):
    before = snapshot(colours)
    catalogued(db, colours)
    select_model(state)
    job = Job(state, "see")
    job.join(60)
    assert (job.state, job.result["new"], job.result["problems"]) == ("done", 3, 0)
    provider = load_settings(state).select("picture-search")
    blue = moments.search(db, provider, "something blue")
    path = {r["content_id"]: os.path.basename(os.fsdecode(r["path"])) for r in db.execute("SELECT * FROM locations")}
    assert {path[m["content_id"]] for m in blue} == {"DJI_20260412071500_0001.mp4", "party.mp4"}
    [middle] = [m for m in blue if path[m["content_id"]].startswith("DJI")]
    assert middle["start"] <= 5 < 7 <= middle["end"] and middle["end"] - middle["start"] <= 8 and 4 <= middle["best"] < 8
    assert {path[m["content_id"]] for m in moments.search(db, provider, "green")} == {"ride2.mp4"}
    [party] = [i for i, name in path.items() if name == "party.mp4"]
    assert {m["content_id"] for m in moments.search(db, provider, "red", {party})} == {party}

    again = Job(state, "see")
    again.join(60)
    assert again.result["new"] == 0  # Every video is looked at once.
    (Path(state) / "colours.weights").write_text("another model")
    other = load_settings(state).select("picture-search")
    assert moments.search(db, other, "blue") == []  # Numbers of different models are never compared.
    provider.close()
    other.close()
    assert snapshot(colours) == before


@needs_ffmpeg
def test_a_drive_that_drops_out_leaves_no_failed_or_incomplete_video(colours, state, db, monkeypatch):
    catalogued(db, colours)
    select_model(state)
    real, tried, away = moments.still, [], []

    def drops(path, time, *rest):
        tried.append((path, time))
        if tried.count((path, time)) == 1 and len(tried) % 2:  # Every second picture fails at first.
            raise StageError("Input/output error")
        if away:
            raise StageError("Input/output error")
        return real(path, time, *rest)

    class Gone:
        def open(self, path):
            raise OSError(53, "The network path was not found")

    def see():
        job = Job(state, "see")
        job.join(60)
        rows = db.execute("SELECT state, output FROM stage_results WHERE stage='moments'").fetchall()
        return job.result, [(r["state"], len(json.loads(r["output"])["at"])) for r in rows]

    monkeypatch.setattr(moments, "still", drops)
    away.append(True)
    with monkeypatch.context() as patch:
        patch.setattr(moments, "LocalFiles", Gone)
        assert see() == ({"new": 0, "problems": 3, "notes": []}, [])  # Nothing is stored, so nothing is wrong for good.
    away.clear()
    tried.clear()
    result, kept = see()
    assert (result["new"], result["problems"]) == (3, 0)
    assert sorted(kept) == [("done", 1), ("done", 2), ("done", 3)]  # One picture for every four seconds.


@needs_ffmpeg
def test_a_model_starts_once_for_many_requests(colours, state, db):
    select_model(state)
    provider = load_settings(state).select("picture-search")
    request = PictureRequest((), ("red",))
    first = ask(provider, request)
    running = provider._process
    assert ask(provider, request) == first and provider._process is running
    running.kill()
    running.wait()
    assert ask(provider, request) == first and provider._process is not running  # It ended, so it starts again.
    running = provider._process
    provider.close()
    assert running.poll() is not None


@pytest.mark.parametrize("answer", [
    {}, {"vectors": []}, {"vectors": [[1, 2]]}, {"vectors": [[1, 2], [1]]}, {"vectors": [[1, float("inf")], [1, 2]]},
    {"vectors": [[], []]}, {"vectors": ["ab", "cd"]}])
def test_invalid_vectors_are_refused(answer):
    with pytest.raises(StageError):
        PictureRequest((), ("a", "b")).parse(answer)
    with pytest.raises(StageError):
        moments._pack([[0.0, 0.0]])


@pytest.mark.parametrize("rows", [1, 3, 4, 5, 130])
def test_blocks_give_exactly_the_sums_of_products(rows):
    make = random.Random(rows)
    ends = (-FULL, FULL, 0, 1, -1)
    lines = [[make.choice(ends) if make.random() < 0.3 else make.randint(-FULL, FULL) for _ in range(768)] for _ in range(rows)]
    block = Block(b"".join(struct.pack("<768h", *line) for line in lines), 768)
    for needle in ([0] * 768, [FULL] + [0] * 767, [-FULL] + [0] * 767, [make.randint(-3000, 3000) for _ in range(768)]):
        assert list(block.scores(needle)) == [math.sumprod(needle, line) for line in lines]
    # The largest sums that numbers of length 1 can lead to, in both directions.
    even = round(FULL / math.sqrt(4096))
    for sign in (1, -1):
        assert list(Block(struct.pack("<4096h", *[FULL] * 4096), 4096).scores([sign * even] * 4096)) == [sign * even * FULL * 4096]


def test_blocks_refuse_incomplete_rows():
    for data in (b"", b"123", b"1234"):
        with pytest.raises(ValueError):
            Block(data, 4)


class Fixed:
    """A model whose answer is always the same row of numbers."""
    info = providers.Info("fixed", "picture-search", "1", "this computer", ())

    def __init__(self, row):
        self.row = row

    def answer(self, request):
        return {"vectors": [self.row] * len(request.texts)}


def one_by_one(db, provider, only=None):
    """The search as it was first written, from row to row."""
    needle, scored = list(moments._unpack(moments._pack([provider.row]))), []
    for row in db.execute("SELECT content_id, output FROM stage_results WHERE state='done' AND stage='moments' ORDER BY result_id"):
        data = json.loads(row["output"])
        rows = moments._unpack(data["vectors"])
        if (only is None or row["content_id"] in only) and data["dimensions"] == len(needle):
            scored.append((row["content_id"], data["duration"], data["at"], [
                math.sumprod(needle, rows[i:i + len(needle)]) / FULL**2 for i in range(0, len(rows), len(needle))]))
    every = sorted(s for *_, scores in scored for s in scores)
    least = max(every[-200:][0], (every[-1] + every[len(every) // 2]) / 2)
    out = {(c, f["start"]): {"content_id": c, **f} for c, length, times, scores in scored
           for f in moments._ranges(times, scores, least, length)}
    return sorted(out.values(), key=lambda r: (-r["score"], r["content_id"], r["start"]))[:40]


def test_the_index_finds_the_same_as_row_by_row_and_reads_only_what_is_new(state, db, monkeypatch):
    make = random.Random(1)
    row = lambda size=24: [make.gauss(0.3, 1) for _ in range(size)]
    provider, index, loads = Fixed(row()), moments.Index(), []
    step, load = moments.stage(provider), moments.Index._load
    monkeypatch.setattr(moments.Index, "TOGETHER", 8)
    monkeypatch.setattr(moments.Index, "_load", staticmethod(lambda db, *key: loads.append(len(key) - 1) or load(db, *key)))
    db.execute("PRAGMA foreign_keys=OFF")

    def add(number, size=24):
        count = make.randint(1, 30)
        output = {"at": [4.0 * i + 2 for i in range(count)], "vectors": moments._pack([row(size) for _ in range(count)]),
                  "dimensions": size, "duration": 4.0 * count}
        db.execute("INSERT INTO stage_results(content_id, stage, version, settings, inputs, context, state, output) "
                   "VALUES(?,?,?,?,'','','done',?)", (number, step.name, step.version, moments.canonical(step.settings), json.dumps(output)))
        db.execute("INSERT INTO locations(dir_id, path, kind, ext, size, mtime_ns, ctime_ns, dev, ino, nlink, first_seen_at, last_seen_at, "
                   "last_enum, content_id) VALUES(1,?,'video','mp4',1,1,1,'','',1,1,1,1,?)", (str(number).encode(), number))

    for number in range(1, 21):
        add(number, 24 if number != 5 else 12)  # One result does not fit and is left out.
    assert moments.search(db, provider, "x", index=index) == one_by_one(db, provider) != []
    assert moments.search(db, provider, "x", {3, 4, 9}, index=index) == one_by_one(db, provider, {3, 4, 9})
    assert loads == [8, 8, 4]
    add(21)
    provider.row = row()
    assert moments.search(db, provider, "x", index=index) == one_by_one(db, provider)
    assert loads == [8, 8, 4, 5]
    db.execute("UPDATE locations SET state='missing' WHERE content_id=2")
    assert moments.search(db, provider, "x", index=index) == one_by_one(db, provider, set(range(1, 22)) - {2})
    assert len(loads) == 4 and moments.search(db, provider, "x", set(), index=index) == []


def test_ranges_do_not_claim_more_than_was_seen():
    times, scores = [2.0, 6.0, 10.0, 400.0], [0.1, 0.9, 0.8, 0.9]
    assert moments._ranges(times, scores, 0.5, 800.0) == [
        {"start": 4.0, "end": 14.0, "best": 6.0, "score": 0.9}, {"start": 396.0, "end": 404.0, "best": 400.0, "score": 0.9}]
    assert moments._ranges(times, [0.9, 0, 0, 0.9], 0.5, 800.0) == [
        {"start": 0.0, "end": 4.0, "best": 2.0, "score": 0.9}, {"start": 396.0, "end": 404.0, "best": 400.0, "score": 0.9}]


# Page

@pytest.fixture
def page(colours, state, db):
    catalogued(db, colours)
    server = web.serve(str(state))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield Client(server)
    server.shutdown()
    server.close()


def ask_page(page, route="/api/find", **query):
    return page.get(f"{route}?{urllib.parse.urlencode(query)}")


@needs_ffmpeg
def test_page_finds_words_without_a_model_and_moments_with_one(page, state):
    data = ask_page(page, q="rain ride", kind="video")
    assert data["total"] == 1 and data["years"] == ["2026"] and "_text" not in data["files"][0]
    pictures = ask_page(page, "/api/find/pictures", q="blue")
    assert not pictures["ready"] and "no provider is selected" in pictures["reason"]
    assert page.send("GET", "/api/see/places")[0].status in (400, 409, 503)
    assert page.send("GET", "/api/find?kind=virus")[0].status == 400
    assert page.send("GET", f"/api/find?q={'x' * 301}")[0].status == 400

    select_model(state)
    assert max(p["files"] for p in page.get("/api/see/places")["places"]) == 3
    page.post("/api/job/start", {"kind": "see"})
    page.server.job.join(60)
    pictures = ask_page(page, "/api/find/pictures", q="blue", folder="birthday")
    assert pictures["ready"] and pictures["seen"] == 3 and pictures["destination"] == "this computer"
    assert names(m["file"] for m in pictures["moments"]) == ["party.mp4"]
    moment = pictures["moments"][0]
    response, body = page.send("GET", f"/media/preview?id={moment['content_id']}&at={moment['best']}")
    assert response.status == 200 and body.startswith(b"\xff\xd8")
    for wrong in ("9999", "-1", "x", "1e3", "nan"):
        assert page.send("GET", f"/media/preview?id={moment['content_id']}&at={wrong}")[0].status == 400


@needs_ffmpeg
def test_a_failing_model_is_reported_and_words_still_work(page, state):
    select_model(state, command=[sys.executable, "-c", "raise SystemExit(3)"])
    page.post("/api/job/start", {"kind": "see"})
    page.server.job.join(60)
    assert page.server.job.result["new"] == 0 and "stopped without an answer" in page.server.job.result["notes"][0]
    assert ask_page(page, q="birthday")["total"] == 1
    with pytest.raises(Unavailable):
        ask(page.server.model("picture-search"), PictureRequest((), ("a",)))


def test_models_are_loaded_again_after_a_change_and_closed_at_the_end(state, db):
    select_model(state)
    server = web.serve(str(state))
    first, closed = server.model("picture-search"), []
    first.close = lambda: closed.append("first")
    changed = Path(state) / providers.SETTINGS_FILE
    os.utime(changed, (0, changed.stat().st_mtime + 5))  # touch() can give the same time again, because clocks move in steps.
    second = server.model("picture-search")
    assert second is not first and closed == ["first"]
    second.close = lambda: closed.append("second")
    server.close()
    assert closed == ["first", "second"]
