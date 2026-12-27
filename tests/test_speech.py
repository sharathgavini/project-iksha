"""Write down and find what is said. The model in these tests only knows loud from quiet."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from conftest import scan, snapshot
from iksha import providers, speech
from iksha.content import ContentReader
from iksha.jobs import Job
from iksha.media import run_tool
from iksha.providers import load_settings
from iksha.stages import Analyzer, StageError, canonical
from test_media import needs_ffmpeg

MODEL = [sys.executable, str(Path(__file__).with_name("speech_model.py"))]


def video(path, length, tone=None, late=0):
    """A generated video. Its tone sounds from one second to another; without a tone it has no sound at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    sound = []
    if tone:
        first, last = (t - late for t in tone)
        sound = ["-itsoffset", str(late), "-f", "lavfi", "-i",
                 f"aevalsrc='0.5*sin(2*PI*440*t)*between(t,{first},{last})':s=16000:d={length - late}", "-c:a", "aac"]
    run_tool("ffmpeg", ["-nostdin", "-f", "lavfi", "-i", f"color=red:s=64x64:r=10:d={length}", *sound, "-c:v", "mpeg4", str(path)])
    return path


@pytest.fixture
def root(tmp_path):
    folder = tmp_path.resolve() / "Library"
    folder.mkdir()
    return folder


def select_model(state, command=MODEL):
    weights = Path(state) / "speech.weights"
    weights.write_text("loud and quiet")
    (Path(state) / providers.SETTINGS_FILE).write_text(json.dumps({"profile": "local", "use": {"transcription": "ears"}, "providers": {
        "ears": {"type": "local", "capability": "transcription", "revision": "1", "command": command, "weights": str(weights)}}}))


def hear(state):
    job = Job(state, "hear")
    job.join(60)
    assert job.state == "done", job.error
    return job.result


def stored(db):
    return [(r["state"], json.loads(r["output"]) if r["output"] else None)
            for r in db.execute("SELECT state, output FROM stage_results WHERE stage='speech' ORDER BY content_id")]


class Counting:
    """The real stand-in, with a count of the questions it gets."""

    def __init__(self, provider):
        self.provider, self.info, self.calls = provider, provider.info, 0

    def answer(self, request):
        self.calls += 1
        return self.provider.answer(request)


@pytest.fixture
def counting(state, db):
    select_model(state)
    provider = load_settings(state).select("transcription")
    yield Counting(provider)
    provider.close()


def analyse(db, root, provider):
    scan(db, root)
    ContentReader(db).identify_unread()
    return Analyzer(db, speech.stages(provider)).run()["speech"]


class Named:
    """Only the name of a model. A search must never ask it anything."""
    info = providers.Info("ears", "transcription", "1", "this computer", ())


def told(db, number, segments, day=1, provider=Named, state="done"):
    """A recording whose transcript is already stored."""
    step = speech.stage(provider)
    db.execute("INSERT OR IGNORE INTO contents(content_id, algorithm, digest, size) VALUES(?,'sha256',?,1)", (number, b"%032d" % number))
    db.execute("INSERT INTO stage_results(content_id, stage, version, settings, inputs, context, state, output) VALUES(?,?,?,?,?,'',?,?)",
               (number, step.name, step.version, canonical(step.settings), str(db.total_changes), state,
                json.dumps({"segments": [{"start": a, "end": b, "text": text} for a, b, text in segments], "duration": 900.0})))
    if not db.execute("SELECT 1 FROM locations WHERE content_id=?", (number,)).fetchone():
        db.execute("INSERT INTO locations(dir_id, path, kind, ext, size, mtime_ns, ctime_ns, dev, ino, nlink, first_seen_at, last_seen_at, "
                   "last_enum, content_id) VALUES(1,?,'video','mp4',1,1,1,'','',1,1,1,1,?)",
                   (f"/x/DJI_202604{day:02d}120000_{number}.mp4".encode(), number))
        db.execute("INSERT INTO stage_results(content_id, stage, version, settings, inputs, context, state, output) "
                   "VALUES(?,'metadata','4','','','','done','{}')", (number,))


@pytest.fixture
def rows(db):
    db.execute("PRAGMA foreign_keys=OFF")
    return db


# Writing down

@needs_ffmpeg
def test_speech_is_stored_with_times_of_the_recording(root, state, db):
    video(root / "ride.mp4", 6, (2, 4))
    before = snapshot(root)
    scan(db, root)
    select_model(state)
    assert hear(state) == {"new": 1, "problems": 0, "notes": []}
    [(done, output)] = stored(db)
    [segment] = output["segments"]
    assert done == "done" and output["duration"] == pytest.approx(6, abs=0.1) and segment["text"] == "tone"
    assert segment["start"] == pytest.approx(2, abs=0.2) and segment["end"] == pytest.approx(4, abs=0.2)
    assert hear(state)["new"] == 0 and snapshot(root) == before


@needs_ffmpeg
def test_sound_that_begins_after_the_picture_keeps_its_time(root, db, counting):
    video(root / "late.mp4", 8, (4, 5), late=2)
    assert analyse(db, root, counting)["ran"] == 1
    [segment] = stored(db)[0][1]["segments"]
    assert segment["start"] == pytest.approx(4, abs=0.2) and segment["end"] == pytest.approx(5, abs=0.2)


@needs_ffmpeg
def test_a_word_at_the_border_of_two_pieces_is_found_once(root, db, counting, monkeypatch):
    monkeypatch.setattr(speech, "PIECE", 4.0)
    monkeypatch.setattr(speech, "OVERLAP", 1.0)
    video(root / "border.mp4", 8, (3.5, 4.5))
    assert analyse(db, root, counting)["ran"] == 1
    [segment] = stored(db)[0][1]["segments"]
    assert segment["start"] == pytest.approx(3.5, abs=0.2) and segment["end"] == pytest.approx(4.5, abs=0.2)
    assert counting.calls == 2


@pytest.mark.parametrize("before, after, expected", [
    ([(299.0, 300.8)], [(299.2, 300.9)], [(299.0, 300.8)]),  # Both pieces think that it is theirs.
    ([(299.1, 301.0)], [(299.0, 300.8)], [(299.1, 301.0)]),  # Both think that it belongs to the other one.
    ([(291.0, 303.0)], [(298.0, 300.0), (300.0, 303.0)], [(291.0, 303.0)]),  # Cut in another way.
    ([(299.5, 300.2)], [(299.5, 306.0)], [(299.5, 306.0)]),  # The first piece ends in the middle of a sentence.
    ([(290.0, 299.0), (304.0, 305.0)], [(295.0, 299.0), (304.0, 307.0)], [(290.0, 299.0), (304.0, 307.0)]),
    ([(298.0, 299.9)], [(300.0, 302.0)], [(298.0, 299.9), (300.0, 302.0)]),
])
def test_pieces_that_disagree_at_the_border_lose_and_double_nothing(before, after, expected):
    make = lambda times: [{"start": a, "end": b, "text": "x"} for a, b in times]  # noqa: E731
    assert [(s["start"], s["end"]) for s in speech._join([make(before), make(after)], 300.0)] == expected


@needs_ffmpeg
def test_no_sound_asks_no_model(root, db, counting):
    video(root / "silent.mp4", 3)
    assert analyse(db, root, counting)["ran"] == 1
    assert stored(db)[0][1]["segments"] == [] and counting.calls == 0


@needs_ffmpeg
def test_a_drive_that_drops_out_leaves_no_transcript(root, state, db, monkeypatch):
    monkeypatch.setattr(speech, "PIECE", 4.0)
    monkeypatch.setattr(speech, "OVERLAP", 1.0)
    video(root / "ride.mp4", 12, (9, 10))
    scan(db, root)
    select_model(state)
    real, calls, mode = speech.sound, [], []

    class Gone:
        def open(self, path):
            raise OSError(53, "The network path was not found")

    def drops(path, start, length):
        calls.append(start)
        if mode == ["gone"] and start > 0:  # The first piece is still read.
            raise StageError("Input/output error")
        if mode == ["cut"] and start > 0:  # FFmpeg reports no failure if the drive stops while it reads.
            return speech._wav(b"\0\0" * 1600 * len(calls))
        if mode == ["moment"] and calls.count(start) == 1:
            raise StageError("Input/output error")
        return real(path, start, length)

    monkeypatch.setattr(speech, "sound", drops)
    mode[:] = ["gone"]
    with monkeypatch.context() as patch:
        patch.setattr(speech, "LocalFiles", Gone)
        assert (hear(state)["problems"], stored(db)) == (1, [])  # Nothing is stored, so nothing is wrong for good.
    mode[:] = ["cut"]
    assert (hear(state)["problems"], stored(db)) == (1, [])
    mode[:] = ["moment"]
    calls.clear()
    assert hear(state)["new"] == 1
    [(done, output)] = stored(db)
    [segment] = output["segments"]
    assert done == "done" and segment["start"] == pytest.approx(9, abs=0.2)


@needs_ffmpeg
def test_a_part_that_can_never_be_read_fails_the_recording(root, state, db, monkeypatch):
    video(root / "ride.mp4", 4, (1, 2))
    scan(db, root)
    select_model(state)

    def broken(*_):
        raise StageError("Invalid data found")
    monkeypatch.setattr(speech, "sound", broken)
    assert hear(state)["problems"] == 1 and stored(db) == [("failed", None)]


@needs_ffmpeg
def test_sound_that_ends_before_the_picture_is_accepted(root, db, counting, monkeypatch):
    monkeypatch.setattr(speech, "PIECE", 4.0)
    monkeypatch.setattr(speech, "OVERLAP", 1.0)
    run_tool("ffmpeg", ["-nostdin", "-f", "lavfi", "-i", "color=red:s=64x64:r=10:d=12", "-f", "lavfi", "-i",
                        "sine=d=2:r=16000,volume=4", "-c:v", "mpeg4", "-c:a", "aac", str(root / "short.mp4")])
    assert analyse(db, root, counting)["ran"] == 1
    [segment] = stored(db)[0][1]["segments"]
    assert segment["end"] == pytest.approx(2, abs=0.2) and counting.calls == 1  # Nothing is asked about no sound.


@needs_ffmpeg
def test_copies_share_one_transcript(root, db, counting):
    video(root / "ride.mp4", 4, (1, 2))
    (root / "copy").mkdir()
    shutil.copy2(root / "ride.mp4", root / "copy/other.mp4")
    scan(db, root)
    ContentReader(db).fingerprint()  # Copies are known as such after "Check duplicates".
    assert analyse(db, root, counting)["ran"] == 1
    assert counting.calls == 1 and len(stored(db)) == 1
    assert analyse(db, root, counting)["ran"] == 0 and counting.calls == 1


# Search

def found(db, text, *rest, **more):
    result = speech.search(db, Named, text, *rest, **more)
    return [(m["content_id"], m["start"], m["end"], m["text"]) for m in result["moments"]], result["partial"]


def test_speech_is_found_across_two_segments(rows):
    told(rows, 1, [(1, 2, "Now turn left"), (5, 7, "at the bridge."), (70, 71, "left again"), (131, 132, "the last bridge")])
    assert speech.search(rows, Named, "left bridge") == {"partial": False, "moments": [
        {"content_id": 1, "start": 1, "end": 7, "best": 1, "text": "Now turn left at the bridge."}]}
    told(rows, 2, [(1, 2, "turn left"), (62, 63, "at the bridge")], day=2)
    assert found(rows, "left bridge", {2}) == ([(2, 1, 2, "turn left"), (2, 62, 63, "at the bridge")], True)
    assert found(rows, "left bridge") == ([(1, 1, 7, "Now turn left at the bridge.")], False)
    told(rows, 3, [(1, 2, "left"), (12, 13, "bridge"), (23.1, 24, "left")])  # Exactly 10 seconds are near enough.
    assert found(rows, "left bridge", {3}) == ([(3, 1, 13, "left bridge")], False)


def test_speech_search_matches_words_like_the_word_search(rows):
    told(rows, 1, [(1, 2, "Écoutez, the GoPro is on my iPhone"), (3, 4, "बारिश में"), (4, 5, "100% <b>wet</b>"), (6, 6, "wet")])
    for text in ("ecou", "gopro", "GoPro", "go pro", "iphone", "iPhones"):
        assert found(rows, text) == ([(1, 1, 2, "Écoutez, the GoPro is on my iPhone")], False), text
    assert found(rows, "बारिश में") == ([(1, 3, 4, "बारिश में")], False)
    assert found(rows, "phone")[0] != [] and found(rows, "opro") == ([], False)  # Only the beginning of a word.
    assert [m[1] for m in found(rows, "wet")[0]] == [4, 6]  # Time decides within a recording.
    assert found(rows, "in the") == found(rows, "") == ([], False)


def test_speech_search_respects_filters_and_missing_files(rows):
    index = speech.Index()
    for number, day in ((1, 3), (2, 9), (3, 6)):
        told(rows, number, [(1, 2, "hello")], day)
    recordings = lambda *rest, **more: [m[0] for m in found(rows, "hello", *rest, index=index, **more)[0]]  # noqa: E731
    assert recordings() == [2, 3, 1]  # The newest first.
    assert recordings(limit=2) == [2, 3] and recordings({1, 3}) == [3, 1] and recordings(set()) == []
    rows.execute("UPDATE locations SET state='missing' WHERE content_id=2")
    assert recordings() == [3, 1]
    rows.execute("UPDATE locations SET state='present' WHERE content_id=2")

    class Other:
        info = providers.Info("ears", "transcription", "2", "this computer", ())
    told(rows, 4, [(1, 2, "hello")], provider=Other)
    told(rows, 5, [(1, 2, "hello")], state="failed")
    assert recordings() == [2, 3, 1]  # Only the selected model.
    told(rows, 3, [(1, 2, "hello there")])  # Heard again, for example after its details were read by a newer version.
    assert recordings() == [2, 3, 1]
    assert found(rows, "hello", {3}, index=index) == ([(3, 1, 2, "hello there")], False)


def test_the_index_reads_each_transcript_once(rows, monkeypatch):
    index, real, loads = speech.Index(), speech.Index._load, []
    monkeypatch.setattr(speech.Index, "_load", staticmethod(lambda db, number: loads.append(number) or real(db, number)))
    for number in (1, 2):
        told(rows, number, [(1, 2, "hello")])
    for _ in range(2):
        assert len(found(rows, "hello", index=index)[0]) == 2
    told(rows, 3, [(1, 2, "hello")])
    assert len(found(rows, "hello", index=index)[0]) == 3 and len(loads) == 3
