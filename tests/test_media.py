import json
import os
import shutil
import sys
import threading
import time

import pytest

from conftest import scan, snapshot
from iksha import clips, fixture, media, paths, providers, web
from iksha.content import ContentReader
from iksha.media import METADATA, STAGES, Previews, parse_probe, run_tool
from iksha.stages import Analyzer, StageError, StageInput
from test_review import Client

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")


@pytest.fixture(scope="session")
def generated(tmp_path_factory):
    root = tmp_path_factory.mktemp("video").resolve() / "media"
    fixture.build(root)
    return root, fixture.build_video(root)


@pytest.fixture
def video(generated, tmp_path):
    root = tmp_path.resolve() / "media"
    shutil.copytree(generated[0] / "camera", root / "camera")
    (root / "imports").mkdir()
    shutil.copy2(generated[0] / "imports/renamed ride.webm", root / "imports")
    return root


def analyse(db, root):
    scan(db, root)
    ContentReader(db, sleep=lambda _: None).fingerprint(every_file=True)
    return Analyzer(db, STAGES).run()


def content(db, path):
    return db.execute("SELECT content_id FROM locations WHERE path=?", (paths.key(str(path)),)).fetchone()[0]


@needs_ffmpeg
def test_metadata_is_stored_once_per_content(video, db, monkeypatch):
    before = snapshot(video)
    first = analyse(db, video)["metadata"]
    ride = content(db, video / "camera/ride.webm")
    assert ride == content(db, video / "imports/renamed ride.webm")
    assert db.execute("SELECT count(*) FROM stage_results WHERE content_id=? AND stage='metadata'", (ride,)).fetchone()[0] == 1
    data = clips.metadata(db, ride)
    assert (round(data["duration"]), data["video"]["width"], data["video"]["height"]) == (12, 320, 180)
    assert (data["video"]["codec"], data["audio"]["codec"]) == ("vp8", "vorbis")
    assert "not verified" in data["captured_at_source"]
    monkeypatch.setattr("iksha.media.run_tool", None)  # Neither good nor damaged files are probed again.
    again = analyse(db, video)["metadata"]
    assert (again["ran"], again["reused"], again["failed"]) == (0, first["ran"], first["failed"])
    damaged = clips.recording(db, content(db, video / "camera/damaged.webm"))
    assert damaged["metadata"] is None and damaged["problem"]
    assert not any(part in damaged["problem"] for part in ("camera", "damaged.webm", str(video)))  # No paths.
    assert snapshot(video) == before


@needs_ffmpeg
def test_ordinary_photos_have_details_and_previews(tmp_path, db):
    root = tmp_path.resolve() / "photos"
    root.mkdir()
    names = ["a.jpg", "B.JPG", "c.png", "d.bmp", "e.tiff", "f.gif", "clip%03d.jpg"]
    if b"libwebp" in run_tool("ffmpeg", ["-encoders"]):
        names.append("g.webp")
    for number, name in enumerate(names):  # Different sizes, so that no two files have the same content.
        made = root / name.replace("%03d", "x")
        run_tool("ffmpeg", ["-f", "lavfi", "-i", f"testsrc2=size={64 + 2 * number}x48:duration=0.04", "-frames:v", "1", str(made)])
        made.rename(root / name)
    shutil.copy(root / "c.png", root / "really-a-png.jpg")
    before = snapshot(root)
    scan(db, root)
    ContentReader(db, sleep=lambda _: None).fingerprint(every_file=True)
    # What an earlier version stored for photos that it could not open.
    db.execute("INSERT INTO stage_results(content_id,stage,version,settings,inputs,context,state,attempts,error) "
               "SELECT content_id,'metadata','1','{}','[]','','failed',1,'Invalid argument' FROM contents")
    done = Analyzer(db, STAGES).run()["metadata"]
    assert (done["ran"], done["failed"]) == (len(names), 0)
    previews = Previews(tmp_path / "state")
    for number, name in enumerate(names):
        item = clips.recording(db, content(db, root / name))
        assert item["metadata"]["video"]["width"] == 64 + 2 * number and not item["problem"]
        assert previews.get(name.encode(), str(root / name), item["metadata"]["duration"]).startswith(b"\xff\xd8")
        assert providers.picture(str(root / name), 0).startswith(b"\xff\xd8")
    assert snapshot(root) == before


@needs_ffmpeg
def test_media_files_cannot_pull_in_other_files_or_options(tmp_path):
    root = tmp_path.resolve()
    secret = root / "secret.wav"
    run_tool("ffmpeg", ["-f", "lavfi", "-i", "sine=duration=1", str(secret)])
    traps = {
        "list.mp4": f"#EXTM3U\n#EXTINF:1,\n{secret}\n#EXT-X-ENDLIST\n",
        "net.mp4": "#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/x.ts\n#EXT-X-ENDLIST\n",
        "concat.mp4": f"ffconcat version 1.0\nfile '{secret}'\n",
    }
    for name, text in traps.items():
        (root / name).write_text(text)
        with pytest.raises(StageError), open(root / name, "rb") as handle:
            METADATA.run(StageInput(handle, str(root / name), len(text), {}, ""))
    shutil.copy(secret, root / "-version.wav")
    with open(root / "-version.wav", "rb") as handle:
        assert METADATA.run(StageInput(handle, str(root / "-version.wav"), 1, {}, ""))["duration"] == 1


@pytest.mark.parametrize("raw", [
    b"", b"[]", b"{}", b'{"streams": 3, "format": {}}', b'{"streams": [1], "format": {}}',
    b'{"streams": [], "format": {}}', b'{"streams": [{"codec_type": "video", "width": 0, "height": 5}], "format": {}}',
])
def test_malformed_probe_output_is_refused(raw):
    with pytest.raises(StageError):
        parse_probe(raw)


def test_hostile_probe_values_are_dropped():
    data = parse_probe(json.dumps({
        "format": {"duration": "nan", "tags": {"make": ["x"], "creation_time": "y" * 5000}},
        "streams": [{"codec_type": "video", "width": 10, "height": 10, "r_frame_rate": "1/0", "codec_name": 5}],
    }).encode())
    assert data["duration"] is None and data["camera_make"] is None and len(data["captured_at"]) == 200
    assert data["video"]["frame_rate"] is None and data["video"]["codec"] is None


def test_missing_tool_is_visible_and_costs_nothing_else(media, db, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    result = analyse(db, media[0])
    assert result["metadata"]["unavailable"] > 0 and result["container"]["ran"] > 0
    assert db.execute("SELECT count(*) FROM stage_results WHERE stage='metadata'").fetchone()[0] == 0


@pytest.mark.skipif(os.name != "posix", reason="uses a shell script as a tool")
def test_tools_are_stopped_when_they_take_too_long_or_say_too_much(tmp_path, monkeypatch):
    script = tmp_path / "tool"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(0o755)
    monkeypatch.setenv("IKSHA_FAKE", str(script))
    with pytest.raises(StageError, match="longer than"):
        run_tool("fake", [], timeout=0.2)
    script.write_text("#!/bin/sh\nexec yes\n")
    with pytest.raises(StageError, match="too much"):
        run_tool("fake", [], timeout=20)


@needs_ffmpeg
def test_preview_cache_is_bounded_and_outside_the_sources(video, state, db):
    analyse(db, video)
    before = snapshot(video)
    clip = str(video / "camera/ride.webm")
    previews = Previews(state, max_bytes=30_000)
    sizes = [len(previews.get(bytes([n]) * 32, clip, 12.0)) for n in range(6)]
    assert sum(sizes) > 30_000 >= sum(f.stat().st_size for f in previews.folder.iterdir()) > 0
    assert not Previews(state / "full", min_free=1 << 62).path(b"x").exists()
    assert snapshot(video) == before


# Clips

@needs_ffmpeg
def test_clips_survive_rename_and_a_replaced_source_needs_review(video, db):
    analyse(db, video)
    path = video / "camera/ride.webm"
    (video / "imports/renamed ride.webm").unlink()
    ride = content(db, path)
    first = clips.save(db, ride, 1, 4.5, ["Rain", " rear  view", "rain"])
    clips.save(db, ride, 4, 6, ["group"])  # Overlaps are allowed.
    clips.save(db, ride, 1.25, 4, ["rain"], "tighter", clip_id=first)
    clip = clips.listing(db, label="RAIN")[0]
    assert (clip["start"], clip["end"], clip["labels"], clip["note"]) == (1.25, 4, ["rain"], "tighter")

    os.rename(path, video / "camera/moved.webm")
    analyse(db, video)
    assert clips.listing(db)[0]["source"]["path"].endswith("moved.webm")
    assert len(clips.listing(db, content_id=ride)) == 2

    moved = video / "camera/moved.webm"
    run_tool("ffmpeg", ["-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=5", "-c:v", "libvpx",
                         "-deadline", "realtime", "-cpu-used", "8", "-threads", "1", str(moved)])
    scan(db, video)
    assert clips.listing(db)[0]["source"]["state"] == "unidentified"
    with pytest.raises(clips.ClipError):
        clips.relink(db, first)
    analyse(db, video)
    late = clips.listing(db)[1]
    assert [c["source"]["state"] for c in clips.listing(db)] == ["replaced", "replaced"]
    clips.relink(db, first)
    assert clips.listing(db, content_id=content(db, moved))[0]["clip_id"] == first
    with pytest.raises(clips.ClipError, match="after the recording"):  # The new version is shorter.
        clips.relink(db, late["clip_id"])
    moved.unlink()
    scan(db, video)
    assert {c["source"]["state"] for c in clips.listing(db)} == {"missing"}


@needs_ffmpeg
def test_invalid_ranges_are_refused(video, db):
    analyse(db, video)
    ride = content(db, video / "camera/ride.webm")
    for start, end in [(-1, 2), (2, 2), (3, 2), (0, 99), ("0", 1), (float("nan"), 1), (True, 2), (None, 1)]:
        with pytest.raises(clips.ClipError):
            clips.save(db, ride, start, end, [])
    assert clips.listing(db) == []


# Through the interface

@needs_ffmpeg
def test_playback_and_clip_routes(video, state, db, tmp_path):
    (video / "camera/page.xmp").write_text("<script>alert(1)</script>")
    analyse(db, video)
    server = web.serve(str(state))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        client = Client(server)
        data = (video / "camera/ride.webm").read_bytes()
        item = next(i for i in client.get("/api/recordings")["items"] if "ride.webm" in i["paths"][0])
        url = f"/media/play?id={item['location_id']}"
        response, body = client.send("GET", url)
        assert (response.status, body, response.getheader("Content-Type")) == (200, data, "video/webm")
        for asked, expected in {"bytes=5-9": data[5:10], "bytes=100-": data[100:], "bytes=-7": data[-7:]}.items():
            response, body = client.send("GET", url, Range=asked)
            assert (response.status, body) == (206, expected)
        assert client.send("GET", url, Range=f"bytes={len(data)}-")[0].status == 416
        response, body = client.send("GET", f"/media/preview?id={item['content_id']}")
        assert response.status == 200 and body.startswith(b"\xff\xd8")

        clip = client.post("/api/clip", {"content_id": item["content_id"], "start": 1, "end": 2, "labels": ["pov"]})
        assert client.get("/api/clips?label=pov")["items"][0]["clip_id"] == clip["clip_id"]
        client.post("/api/clip", {"content_id": item["content_id"], "start": 2, "end": 1}, expect=400)
        client.post("/api/clip/remove", clip)
        client.post("/api/clip/remove", clip, expect=404)

        away = video.rename(video.with_name("away"))  # A drive that stops answering is not a format problem.
        for path in (url, f"/media/preview?id={item['content_id']}"):
            response, body = client.send("GET", path)
            assert response.status == 404 and b"cannot reach this file now" in body
        away.rename(video)
        assert client.send("GET", url)[0].status == 200

        text = db.execute("SELECT location_id FROM locations WHERE ext='xmp'").fetchone()[0]
        assert client.send("GET", f"/media/play?id={text}")[0].status == 404
        secret = tmp_path / "secret.webm"
        secret.write_bytes(b"secret")
        if os.name == "posix":  # A file swapped for a link after the scan.
            for path in item["paths"]:
                os.unlink(path)
                os.symlink(secret, path)
            assert client.send("GET", url)[0].status == 404
        db.execute("DELETE FROM roots")
        assert client.send("GET", url)[0].status == 404
    finally:
        server.shutdown()
        server.close()


def test_a_tool_is_stopped_together_with_what_it_started(tmp_path, monkeypatch):
    """Chocolatey puts a small program in front of FFmpeg. If only that one ends, reading would wait forever."""
    # The arguments begin with "-v error", so Python runs this file.
    (tmp_path / "error").write_text("import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'import time; time.sleep(30)'])\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(media, "tool", lambda name: sys.executable)
    began = time.monotonic()
    with pytest.raises(StageError, match="took longer than 2 seconds"):
        media.run_tool("ffmpeg", [], timeout=2)
    assert time.monotonic() - began < 20
