"""Suggestions of videos to look at first. The recordings are generated, so real footage may behave differently."""

import io
import json
import shutil
import threading
import time

import pytest

from conftest import scan, snapshot
from iksha import footage, suggest
from iksha.cli import main
from iksha.content import ContentReader
from iksha.footage import LOOK, LOOK_STAGES, blocks
from iksha.jobs import Job
from iksha.media import run_tool
from iksha.stages import Analyzer, StageError, canonical
from test_media import content, needs_ffmpeg
from test_review import client  # noqa: F401

DARK, LIVELY = "color=0x050505:s=640x360:r=10", "testsrc2=s=640x360:r=10"
SCENES = {  # Several scenes follow each other within a video.
    "dark": ([(DARK, 8)], None),
    "dark talk": ([(DARK, 8)], "sine"),
    "still": ([("smptehdbars=s=640x360:r=10", 30)], "anullsrc"),
    "mixed": ([(LIVELY, 6), (DARK, 6), (LIVELY, 6)], "sine"),
    "blurred": ([("testsrc2=s=1920x1080:r=10,gblur=20", 6)], None),
    "normal": ([(LIVELY, 8)], "sine"),
    "short": ([(LIVELY, 1)], None),
    # Hardly anything moves, but something does. Such a video must not be called still.
    "bird": ([("color=gray:s=640x360:r=10,drawgrid=w=100:h=100:t=2,format=yuv420p[a];"
               "color=white:s=20x20:r=10[b];[a][b]overlay=x=30*t:y=110", 21)], None),
}


@pytest.fixture(scope="session")
def scenes(tmp_path_factory):
    root = tmp_path_factory.mktemp("scenes").resolve() / "media"
    root.mkdir()
    for name, (parts, sound) in SCENES.items():
        total = sum(seconds for _, seconds in parts)
        inputs = [a for source, seconds in parts for a in ("-f", "lavfi", "-t", str(seconds), "-i", f"{source},noise=alls=8:allf=t")]
        inputs += ["-f", "lavfi", "-t", str(total), "-i", sound] if sound else []
        joined = "".join(f"[{i}:v]" for i in range(len(parts))) + f"concat=n={len(parts)}[v]"
        run_tool("ffmpeg", ["-nostdin", *inputs, "-filter_complex", joined, "-map", "[v]",
                            *(["-map", f"{len(parts)}:a", "-c:a", "pcm_s16le"] if sound else []),
                            "-c:v", "mpeg4", "-q:v", "4", "-pix_fmt", "yuv420p", "-g", "10", str(root / f"{name}.mkv")])
    return root


def look(db, root):
    scan(db, root)
    ContentReader(db).identify_unread()
    return Analyzer(db, LOOK_STAGES).run()["footage"]


@needs_ffmpeg
def test_noticeable_videos_are_listed_with_times_and_the_rest_is_not(scenes, db):
    before = snapshot(scenes)
    assert look(db, scenes)["ran"] == len(SCENES)
    built = suggest.build(db)
    items = {i["path"].replace("\\", "/").rsplit("/", 1)[-1][:-4]: i for i in built["items"]}
    level = {name: item["level"] for name, item in items.items()}
    assert level == {"dark": 1, "still": 1, "blurred": 1, "short": 1, "dark talk": 2, "mixed": 3}
    assert {name: [(f["reason"], f["sound"]) for f in item["findings"]] for name, item in items.items()} == {
        "dark": [("dark", "none")], "still": [("still", "quiet")], "blurred": [("blurred", "none")], "short": [("short", "none")],
        "dark talk": [("dark", "heard")], "mixed": [("dark", "heard")]}
    [part] = items["mixed"]["findings"]
    assert 5.9 <= part["start"] <= 7.1 and 10.5 <= part["end"] <= 12  # Never into the scene that follows.
    assert built["counts"] == {"videos": 8, "looked": 8, "failed": 0, "waiting": 0, "clear": 2}
    assert suggest.places(db) == []
    assert look(db, scenes)["reused"] == len(SCENES)
    assert snapshot(scenes) == before


def measured(at, sound="none", length=None, **values):
    count = len(at)
    usual = {"brightest": 200, "contrast": 150, "change": 50, "detail": 20}
    data = {k: values.get(k) if isinstance(values.get(k), list) else [values.get(k, v)] * count for k, v in usual.items()}
    state = sound if isinstance(sound, str) else "measured"
    return {"at": [round(t * 1000) for t in at], **data, "duration": length or at[-1] + 1, "sound_state": state,
            "sound": {"seconds": 1.0, "levels": sound} if state == "measured" else None}


def test_nothing_is_claimed_about_time_without_pictures():
    assert suggest.findings(measured([0, 20, 40, 60], brightest=5)) == []
    [found] = suggest.findings(measured([0, 1, 2, 3, 4, 40, 41], brightest=5))
    assert (found["start"], found["end"]) == (0, 4)
    [late] = suggest.findings(measured(range(10), length=60))  # The rest could not be read.
    assert (late["reason"], late["start"], late["end"]) == ("partly", 9, 60)
    assert suggest._judge(measured(range(10), length=60))["level"] == 3


@pytest.mark.parametrize("sound, expected", [
    ("unknown", "unknown"), ([-80] * 10, "quiet"), ([-80, -20, *[-80] * 8], "quiet"), ([-80] * 5 + [-20] * 5, "heard"),
    ([-80] * 3, "unknown"), ([], "unknown")])
def test_unknown_sound_never_counts_as_silence(sound, expected):
    judged = suggest._judge(measured(range(10), sound, brightest=5))
    assert judged["findings"][0]["sound"] == expected
    assert judged["level"] == (1 if expected == "quiet" else 2)


@pytest.mark.parametrize("data", [
    b"\x00", b"\x1f\x43\xb6\x75\xff\xa3\x85abc", b"\xa3\x10\x7f\xff\xff", b"\xa3\xff"])
def test_unexpected_tool_output_is_refused(data):
    with pytest.raises(StageError):
        list(blocks(io.BytesIO(data)))


@needs_ffmpeg
def test_sound_that_cannot_be_read_is_unknown(scenes, db, monkeypatch):
    measure = footage._measure

    def without_sound(job, sound):
        if sound:
            raise StageError("no decoder")
        return measure(job, sound)
    monkeypatch.setattr(footage, "_measure", without_sound)
    look(db, scenes)
    assert {f["sound"] for i in suggest.build(db)["items"] if "mixed" in i["path"] for f in i["findings"]} == {"unknown"}


def cut_off(monkeypatch, *seconds):
    """FFmpeg reports no error if the drive stops in the middle. Each number is where one more reading ends."""
    real, readings = blocks, []

    def shorter(stream):
        readings.append(1)
        end = seconds[len(readings) - 1] if len(readings) <= len(seconds) else None
        yield from [b for b in real(stream) if end is None or b[1] < end * 1000]
    monkeypatch.setattr(footage, "blocks", shorter)
    return readings


@needs_ffmpeg
@pytest.mark.parametrize("name", ["normal", "blurred"])  # With and without sound.
def test_a_video_that_was_not_read_to_its_end_is_read_again(name, scenes, db, tmp_path, monkeypatch):
    root = tmp_path.resolve() / "one"
    root.mkdir()
    shutil.copy2(scenes / f"{name}.mkv", root)
    readings = cut_off(monkeypatch, 3, 2)
    assert look(db, root) == {"ran": 0, "reused": 0, "failed": 0, "busy": 0, "blocked": 0, "unavailable": 1}
    assert len(readings) == 2 and suggest.build(db)["counts"]["looked"] == 0  # Nothing is stored, so it is tried again.
    readings = cut_off(monkeypatch, 3)
    assert look(db, root)["ran"] == 1 and len(readings) == 2
    [(output,)] = db.execute("SELECT output FROM stage_results WHERE stage='footage'")
    assert json.loads(output)["at"][-1] > 4000


@needs_ffmpeg
def test_a_video_that_really_ends_early_is_accepted(scenes, db, tmp_path, monkeypatch):
    root = tmp_path.resolve() / "one"
    root.mkdir()
    shutil.copy2(scenes / "normal.mkv", root)
    readings = cut_off(monkeypatch, 3, 3)
    assert look(db, root)["ran"] == 1 and len(readings) == 2


@needs_ffmpeg
def test_a_drive_that_is_gone_leaves_no_measurement(scenes, db, tmp_path, monkeypatch):
    root = tmp_path.resolve() / "one"
    root.mkdir()
    shutil.copy2(scenes / "normal.mkv", root)

    class Gone:
        def open(self, path):
            raise OSError(53, "The network path was not found")
    monkeypatch.setattr(footage, "LocalFiles", Gone, raising=False)
    cut_off(monkeypatch, 3, 3)
    assert look(db, root)["unavailable"] == 1


@needs_ffmpeg
@pytest.mark.parametrize("pictures, sound", [("90", True), ("90", False), ("1000", True)])
def test_videos_with_few_full_pictures_are_read_only_once(pictures, sound, db, tmp_path, monkeypatch):
    root = tmp_path.resolve() / "one"
    root.mkdir()
    run_tool("ffmpeg", ["-nostdin", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=10:d=35", *(["-f", "lavfi", "-i", "sine=d=35"] if sound else []),
                        "-c:v", "mpeg4", "-g", pictures, "-sc_threshold", "1000000000", "-c:a", "pcm_s16le", str(root / "rare.mkv")])
    readings = cut_off(monkeypatch)
    assert look(db, root)["ran"] == 1 and len(readings) == 1


@needs_ffmpeg
def test_looking_can_stop_inside_a_video(scenes, db, state, monkeypatch):
    scan(db, scenes)
    inside = threading.Event()
    real = footage.blocks

    def slow(stream):
        for block in real(stream):
            inside.set()
            time.sleep(0.02)
            yield block
    monkeypatch.setattr(footage, "blocks", slow)
    job = Job(state, "look")
    assert inside.wait(20)
    job.stop()
    job.join(10)
    assert job.state == "stopped"
    assert db.execute("SELECT count(*) FROM stage_results WHERE state='running'").fetchone()[0] == 0
    monkeypatch.setattr(footage, "blocks", real)
    job = Job(state, "look")
    job.join(60)
    shown = job.show()
    assert job.state == "done" and shown["size"] == 0 and shown["done"] == shown["files"] > 0


def store(db, root, name, look):
    db.execute("INSERT INTO stage_results(content_id,stage,version,settings,inputs,context,state,attempts,output,output_hash,finished_at)"
               " VALUES(?,?,?,?,'[]','','done',1,?,?,1)",
               (content(db, root / name), LOOK.name, LOOK.version, canonical(LOOK.settings), json.dumps(look), name))


def test_decisions_on_the_page(client, db, media, capsys, state):  # noqa: F811
    from iksha import fixture
    root, _ = media
    for name in ("new/a.mp4", "new/deep/b.mp4", "new/IMG_1.MOV", "new/IMG_1.JPG", "new/c.mp4"):
        fixture.write(root / name, name, 70_000)
    scan(db, root)
    ContentReader(db).identify_unread()
    places = {p["path"].replace("\\", "/").rsplit("/", 1)[-1]: p for p in client.get("/api/look/places")["places"]}
    assert places["new"]["files"] == 4 and places["deep"]["files"] == 1
    store(db, root, "new/a.mp4", measured(range(10), brightest=5))
    store(db, root, "new/deep/b.mp4", measured(range(40), brightest=[5] * 10 + [200] * 30))
    store(db, root, "new/IMG_1.MOV", measured([0, 1, 2], brightest=5))  # Belongs to a photo.
    before = snapshot(root)
    data = client.get("/api/suggestions")
    assert [i["level"] for i in data["items"]] == [1, 3] and data["counts"]["looked"] == 3
    number = data["items"][0]["content_id"]
    client.post("/api/judge", {"content_id": number, "decision": "discard"})
    data = client.get("/api/suggestions?view=discard")
    assert [i["content_id"] for i in data["items"]] == [number] and data["views"] == {"open": 1, "keep": 0, "discard": 1, "unsure": 0}
    assert data["judged"] == [{"reason": "dark", "text": "almost black", "keep": 0, "discard": 1, "unsure": 0}]
    ContentReader(db).fingerprint(every_file=True)  # The file gets its lasting identity, and the decision stays.
    assert client.get("/api/suggestions?view=discard")["total"] == 1
    number = client.get("/api/suggestions?view=discard")["items"][0]["content_id"]
    client.post("/api/judge", {"content_id": number, "decision": None})
    assert client.get("/api/suggestions")["total"] == 2
    for body, status in (({"content_id": number, "decision": "delete"}, 400), ({"content_id": 10**9, "decision": "keep"}, 404),
                         ({"decision": "keep"}, 400)):
        client.post("/api/judge", body, expect=status)
    assert client.send("GET", "/api/suggestions?view=x")[0].status == 400
    client.post("/api/job/start", {"kind": "look", "dir_id": 10**9}, expect=404)
    assert main(["--state", str(state), "suggestions"]) == 0 and "almost black" in capsys.readouterr().out
    assert snapshot(root) == before


@needs_ffmpeg
def test_only_the_chosen_folder_is_looked_at(client, db, media, scenes):  # noqa: F811
    root, _ = media
    for name in ("one", "two"):
        (root / name).mkdir()
        (root / name / "x.mkv").write_bytes((scenes / "dark.mkv").read_bytes() + name.encode())
    scan(db, root)
    one = next(p for p in client.get("/api/look/places")["places"] if p["path"].endswith("one"))
    client.post("/api/job/start", {"kind": "look", "dir_id": one["dir_id"]})
    deadline = time.monotonic() + 30
    while client.get("/api/job")["job"]["state"] == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert client.get("/api/suggestions")["counts"]["looked"] == 1


def test_review_page_routes_need_the_session(client):  # noqa: F811
    assert client.send("GET", "/api/suggestions", Cookie="x=1")[0].status == 403
    assert client.send("POST", "/api/judge", {}, Origin="http://evil.example")[0].status == 403
