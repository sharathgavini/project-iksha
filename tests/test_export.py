"""Clips saved as new video files: whole, exact, without private data, and never over another file."""

import json
import os

import pytest

from conftest import scan, snapshot
from iksha import clips, export, fixture, paths
from iksha.content import ContentReader
from iksha.media import METADATA, media_input, run_tool
from iksha.progress import Progress, StopWork
from iksha.stages import Analyzer
from test_jobs import wait
from test_media import needs_ffmpeg
from test_review import client  # noqa: F401


def make(path, graph="testsrc=s=322x242:r=10:d=12", *more):
    path.parent.mkdir(parents=True, exist_ok=True)
    run_tool("ffmpeg", ["-nostdin", "-f", "lavfi", "-i", graph, "-f", "lavfi", "-i", "sine=d=12", "-c:v", "mpeg4", "-g", "50", "-q:v", "3",
                        "-metadata", "location=+48.1+011.5/", "-metadata", "title=secret", *more, str(path)])


def probe(path):
    return json.loads(run_tool("ffprobe", ["-print_format", "json", "-show_format", "-show_streams", "-count_frames", *media_input(str(path))]))


def ready(db, root):
    scan(db, root)
    ContentReader(db).identify_unread()
    Analyzer(db, [METADATA]).run()
    return {os.path.basename(os.fsdecode(r["path"])): r["content_id"] for r in db.execute("SELECT * FROM locations WHERE content_id IS NOT NULL")}


@pytest.fixture
def ride(tmp_path, db):
    root = tmp_path.resolve() / "library"
    make(root / "ride.mp4")
    return root, ready(db, root)["ride.mp4"]


@needs_ffmpeg
def test_from_the_page(client, db, ride, state, tmp_path, monkeypatch):  # noqa: F811
    root, content = ride
    before, target = snapshot(root), tmp_path.resolve() / "To post"
    number = clips.save(db, content, 3.3, 7.3, ["Fast: descent/"])
    assert client.get("/api/export")["folder"].endswith("Iksha clips")
    for count in (1, 2):
        client.post("/api/export", {"clip_ids": [number, number], "folder": str(target)})
        job = wait(client)
        assert job["state"] == "done" and job["result"]["new"] == 1 and job["result"]["notes"] == []
        assert len(list(target.iterdir())) == count  # A second time makes a second file.
    names = sorted(p.name for p in target.iterdir())
    assert names == ["ride 0.03-0.07 fast_ descent_ (2).mp4", "ride 0.03-0.07 fast_ descent_.mp4"]
    found = probe(target / names[1])
    video, audio = found["streams"]
    assert (video["codec_name"], video["pix_fmt"], video["width"], video["height"], audio["codec_name"]) == ("h264", "yuv420p", 322, 242, "aac")
    assert int(video["nb_read_frames"]) == 40  # Every picture of these 4 seconds, although no key frame is at the start.
    assert not {"location", "title", "creation_time"} & found["format"]["tags"].keys()
    assert client.get("/api/export")["folder"] == str(target) and snapshot(root) == before
    opened = []
    monkeypatch.setattr("iksha.desktop.open_file", opened.append)
    client.post("/api/export/show", {})
    assert opened == [str(target)]


@needs_ffmpeg
def test_the_first_picture_is_the_chosen_one(db, ride, tmp_path):
    """Compared with the recording itself: the same moment, and nearly the same picture."""
    root, content = ride
    target = tmp_path / "out"
    target.mkdir()
    export.export(db, Progress(), [clips.save(db, content, 6.7, 8, [])], str(target))

    def picture(path, at):
        return run_tool("ffmpeg", ["-nostdin", "-ss", str(at), *media_input(str(path)), "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"])

    made = picture(next(target.iterdir()), 0)

    def far(at):
        return sum(abs(a - b) for a, b in zip(made, picture(root / "ride.mp4", at), strict=True)) / len(made)

    assert far(6.7) < 2 and far(6.7) < far(6.5) and far(6.7) < far(6.9)


@needs_ffmpeg
def test_hdr_large_and_turned_recordings(db, tmp_path):
    root, target = tmp_path.resolve() / "library", tmp_path / "out"
    target.mkdir()
    color = ["-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc"]
    make(root / "hdr.mp4", "testsrc=s=320x240:r=5:d=2,format=yuv420p10le", "-t", "2", "-c:v", "libx265", "-x265-params",
         "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc", *color)
    make(root / "large.mp4", "color=red:s=5312x2988:r=2:d=2", "-t", "2")
    make(root / "plain.mp4", "testsrc=s=320x180:r=5:d=2", "-t", "2")
    run_tool("ffmpeg", ["-nostdin", "-display_rotation", "90", "-i", str(root / "plain.mp4"), "-c", "copy", str(root / "turned.mp4")])
    known = ready(db, root)
    for name in ("hdr", "large", "turned"):
        assert export.export(db, Progress(), [clips.save(db, known[f"{name}.mp4"], 0, 1.5, [])], str(target))["notes"] == []
    hdr, large, turned = (probe(target / f"{n} 0.00-0.01.mp4")["streams"][0] for n in ("hdr", "large", "turned"))
    assert (hdr["codec_name"], hdr["pix_fmt"], hdr["color_transfer"], hdr["codec_tag_string"]) == ("hevc", "yuv420p10le", "arib-std-b67", "hvc1")
    assert (large["width"], large["height"]) == (3840, 2160) and (turned["width"], turned["height"]) == (180, 320)


@needs_ffmpeg
def test_what_cannot_be_saved_is_told_and_the_rest_goes_on(db, ride, tmp_path):
    root, content = ride
    make(root / "round.insv", "testsrc=s=64x64:r=5:d=3", "-t", "3", "-f", "mp4")
    make(root / "gone.mp4", "testsrc=s=64x64:r=6:d=3", "-t", "3")
    known = ready(db, root)
    numbers = [clips.save(db, known[n], 0, 2, []) for n in ("round.insv", "gone.mp4", "ride.mp4")]
    (root / "gone.mp4").write_bytes(b"something else")
    (target := tmp_path / "out").mkdir()
    result = export.export(db, Progress(), [*numbers, 999], str(target))
    assert result["new"] == 1 and result["problems"] == 3 and len(result["notes"]) == 3
    assert [p.name for p in target.iterdir()] == ["ride 0.00-0.02.mp4"]


@needs_ffmpeg
def test_stopping_or_a_problem_leaves_no_half_file(db, ride, tmp_path, monkeypatch):
    number = clips.save(db, ride[1], 0, 10, [])
    (target := tmp_path / "out").mkdir()
    progress = Progress()
    monkeypatch.setattr(progress, "expired", lambda: False)
    progress.stop()
    with pytest.raises(StopWork):
        export.export(db, progress, [number], str(target))
    assert list(target.iterdir()) == []
    monkeypatch.setattr(export, "parse_probe", lambda _: {"video": {}, "duration": 3})
    assert "not complete" in export.export(db, Progress(), [number], str(target))["notes"][0]
    assert list(target.iterdir()) == []


def test_a_taken_name_is_never_replaced(tmp_path, monkeypatch):
    (tmp_path / "a.mp4").write_text("old")
    (part := tmp_path / "part").write_text("new")
    export._publish(str(part), str(tmp_path), "a")
    assert (tmp_path / "a.mp4").read_text() == "old" and (tmp_path / "a (2).mp4").read_text() == "new" and not part.exists()


def test_the_folder_is_outside_library_and_state(client, db, media, state, tmp_path):  # noqa: F811
    root, _ = media
    before = snapshot(root)
    for folder in (root, root / "new", root / "imports", state, state / "new", tmp_path / "none" / "new"):
        client.post("/api/export", {"clip_ids": [1], "folder": str(folder)}, expect=409)
    fixture.write(tmp_path / "file", "x", 5)
    client.post("/api/export", {"clip_ids": [1], "folder": str(tmp_path / "file")}, expect=409)
    for body in ({"clip_ids": [], "folder": str(tmp_path)}, {"clip_ids": ["1"], "folder": str(tmp_path)}, {"clip_ids": [1], "folder": "here"},
                 {"clip_ids": [1]}, {"clip_ids": [1] * 501, "folder": str(tmp_path)}):
        client.post("/api/export", body, expect=400)
    client.post("/api/job/start", {"kind": "export"}, expect=400)
    assert snapshot(root) == before and not (state / "new").exists() and not (state / export.SETTINGS).exists()
    (state / export.SETTINGS).write_text("[]")
    assert client.get("/api/export")["folder"]


@pytest.mark.skipif(os.name == "nt", reason="links need a special right on Windows")
def test_a_link_into_the_library_is_refused(db, media, state, tmp_path):
    scan(db, media[0])
    (tmp_path / "link").symlink_to(media[0])
    with pytest.raises(paths.PathError, match="outside your library"):
        export.prepare(db, state, str(tmp_path / "link" / "new"))


def test_names_are_safe():
    clip = {"start": 61.5, "end": 3600, "labels": ["a/b", "..\\c", "été"]}
    assert export._name(clip, "/x/CON:?.mp4") == "CON__ 1.01-60.00 a_b .._c été"
