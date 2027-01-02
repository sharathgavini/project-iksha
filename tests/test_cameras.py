"""Files shaped like those of real cameras. They are generated, so they do not prove support for real ones."""

import pytest

from conftest import scan, snapshot
from iksha import clips, fixture, library
from iksha.companions import group_key
from iksha.content import ContentReader
from iksha.exif import EXIF
from iksha.media import STAGES, Previews, picture_input, run_tool
from iksha.stages import Analyzer, StageError
from test_library import exif_of
from test_media import content, needs_ffmpeg

TAKEN = ("2026:01:01 08:00:00", "+05:30")


def places(db):
    return {i["name"].decode(): i for i in library.build(db)}


def analyse(db, root, stages):
    scan(db, root)
    ContentReader(db, sleep=lambda _: None).fingerprint(every_file=True)
    return Analyzer(db, stages).run()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture(scope="module")
def pictures(tmp_path_factory):
    """A picture that is red at the top and blue below, as JPEG and HEVC."""
    folder = tmp_path_factory.mktemp("pictures")
    look = ["-f", "lavfi", "-i", "color=red:size=160x120:duration=0.04", "-vf", "drawbox=y=60:h=60:color=blue:t=fill",
            "-frames:v", "1"]
    run_tool("ffmpeg", [*look, str(folder / "a.jpg")])
    run_tool("ffmpeg", [*look, "-c:v", "libx265", "-pix_fmt", "yuv420p", "-x265-params", "log-level=none", str(folder / "a.hevc")])
    return (folder / "a.jpg").read_bytes(), (folder / "a.hevc").read_bytes()


def shown(path, tmp_path):
    """Width, height and the colour in the middle of the left edge and of the top edge of a preview."""
    (tmp_path / "state").mkdir(exist_ok=True)
    data = Previews(tmp_path / "state").get(path.name.encode(), str(path), None)
    small = write(tmp_path / "preview.jpg", data)
    pixels = run_tool("ffmpeg", ["-i", str(small), "-vf", "scale=8:8", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"])
    size = run_tool("ffprobe", ["-show_entries", "stream=width,height", "-of", "csv=p=0", str(small)]).decode().strip()

    def colour(x, y):
        r, g, b = pixels[(y * 8 + x) * 3:][:3]
        return "red" if r > b else "blue"
    return size, colour(4, 1), colour(4, 6), colour(1, 4), colour(6, 4)


def test_dates_and_cameras(tmp_path):
    for name, data, camera in (
        ("a.CR3", fixture.cr3("Canon", "Canon EOS Test", *TAKEN, b"\xff\xd8\xff"), "Canon EOS Test"),
        ("a.HEIC", fixture.heic(fixture.exif_block("Apple", "Phone", *TAKEN), b"\0\0\1\x40\1x", (4032, 3024)), "Phone"),
        ("a.MP4", fixture.sony_mp4("2026-01-01T08:00:00+05:30"), "ILCE-TEST"),
        ("b.MP4", fixture.sony_mp4("2026-01-01T08:00:00+05:30", inside_moov=True), "ILCE-TEST"),
    ):
        found = exif_of(write(tmp_path / name, data))
        assert (found["captured_at"], found["time_zone"], found["camera_model"]) == ("2026-01-01T08:00:00", "+05:30", camera)


@pytest.mark.parametrize("data,maker,model", [
    (fixture.dji_mp4("DJI Test Camera"), "DJI", "DJI Test Camera"),
    (fixture.dji_mp4("DJI Test Camera", wide=True), "DJI", "DJI Test Camera"),
    (fixture.dji_mp4(None, "dvtm_PP-101.proto"), "DJI", "PP-101"),
    (fixture.insta360_mp4("Insta360 Test"), "Insta360", "Insta360 Test"),
    (fixture.insta360_mp4("Insta360 Test", table=False), "Insta360", "Insta360 Test"),
])
def test_action_cameras_are_named(tmp_path, data, maker, model):
    found = exif_of(write(tmp_path / "a.mp4", data))
    assert (found["camera_make"], found["camera_model"], found["captured_at"]) == (maker, model, None)


@pytest.mark.parametrize("make,model,shown", [
    ("DJI", "OW001", "DJI Osmo Nano"), ("DJI", "DJI OW001", "DJI Osmo Nano"), ("DJI", "PP-101", "DJI Osmo Pocket 3"),
    ("DJI", "DJI New Thing", "DJI New Thing"), ("DJI", None, "DJI"), ("DJI", "Osmo X", "DJI Osmo X"),
    ("Insta360", "Insta360 X9", "Insta360 X9"), ("Arashi Vision", "Insta360 X9", "Insta360 X9"),
    ("samsung", "SM-1", "Samsung SM-1"), ("motorola", "motorola edge", "Motorola edge"), ("--", "--", None),
    ("DJI", "OsmoPocket4P", "DJI Osmo Pocket 4P"), ("DJI", "PP-041", "DJI Osmo Pocket 4P"), ("SONY", "ILCE-7M4", "Sony ILCE-7M4"), (None, None, None)])
def test_camera_names(make, model, shown):
    assert library._camera(make, model) == shown


def test_action_camera_videos_keep_the_time_in_their_name(tmp_path, db):
    root = tmp_path.resolve() / "r"
    write(root / "DJI_20260101083000_0001_D.MP4", fixture.dji_mp4("DJI Test Camera"))
    analyse(db, root, [EXIF])
    [item] = library.build(db)
    assert (item["camera"], item["source"], item["taken"].hour) == ("DJI Test Camera", "file name", 8)


def test_coverage_shows_how_names_are_built_but_no_words(tmp_path, db):
    root = tmp_path.resolve() / "r"
    for name in ("Anna WhatsApp Image 2026-01-02 at 10.20.30", "Bernd WhatsApp Image 2026-03-04 at 11.22.33", "Clara", "ЖЖ", "日本"):
        write(root / f"{name}.jpeg", name.encode())
    write(root / "only once 7.jpeg", b"1")
    analyse(db, root, [EXIF])
    assert library.coverage(db)["undated_names"] == [
        {"shape": "x.jpeg", "files": 3}, {"shape": "x WhatsApp Image 9999-99-99 at 99.99.99.jpeg", "files": 2}]


def test_damaged_containers_never_fail_or_hang(tmp_path):
    for data in (fixture.dji_mp4("DJI Test"), fixture.insta360_mp4("Insta360 T"), fixture.insta360_mp4("T", table=False),
                 fixture.cr3("Canon", "R", *TAKEN, b"\xff\xd8\xffx"), fixture.sony_mp4("2026-01-01T08:00:00+05:30"),
                 fixture.heic(fixture.exif_block("Apple", "P", *TAKEN), b"\0\0\1\x40\1x", (100, 80)),
                 fixture.raw_with_preview("SONY", "X", b"\xff\xd8\xffx")):
        for cut in range(len(data)):
            for rest in (b"", b"\xff" * (len(data) - cut), b"\0" * (len(data) - cut)):
                path = write(tmp_path / "x", data[:cut] + rest)
                exif_of(path)
                try:
                    with picture_input(str(path)):
                        pass
                except StageError:
                    pass


def test_one_ride_on_many_cameras(tmp_path, db):
    root = tmp_path.resolve() / "ride"
    write(root / "sony/C0001.MP4", fixture.sony_mp4("2026-01-01T08:00:00+05:30"))
    write(root / "sony/DSC00001.ARW", fixture.exif_block("SONY", "ILCE-TEST", "2026:01:01 08:10:00", "+05:30"))
    write(root / "canon/IMG_0001.CR3", fixture.cr3("Canon", "Canon EOS Test", "2026:01:01 08:20:00", "+05:30", b""))
    write(root / "dji/DJI_20260101083000_0001_D.MP4", b"dji")
    write(root / "insta/VID_20260101_084000_00_001.insv", b"insta")
    write(root / "phone/IMG_0002.HEIC",
          fixture.heic(fixture.exif_block("Apple", "Phone", "2026:01:01 08:50:00"), b"\0\0\1\x40\1x", (100, 80)))
    write(root / "phone/PXL_20260101_030000123.mp4", b"This name is in UTC.")
    analyse(db, root, [EXIF])
    [event] = library.overview(db)["events"]
    assert event["files"] == 7
    pixel = places(db)["PXL_20260101_030000123.mp4"]
    assert (pixel["taken"].isoformat(), pixel["source"], pixel["zone"]) == ("2026-01-01T08:30:00", library.ESTIMATED, None)
    assert event["cameras"]["Sony ILCE-TEST"] == 2  # Photo and video spell the maker differently.
    assert places(db)["DJI_20260101083000_0001_D.MP4"]["source"] == "file name"
    assert places(db)["C0001.MP4"]["source"] == "camera record"


def test_name_time_wins_over_a_tag_that_may_be_utc(tmp_path, db):
    root = tmp_path.resolve() / "r"
    write(root / "DJI_20260101083000_0001_D.MP4", b"a")
    write(root / "DJI_20269901083000_0002_D.MP4", b"b")
    write(root / "IMG_0003.MOV", b"c")
    analyse(db, root, [])
    for name, tag in (("DJI_20260101083000_0001_D.MP4", "2026-01-01T03:00:00.000000Z"),
                      ("DJI_20269901083000_0002_D.MP4", "2026-01-01T03:00:00.000000Z"),
                      ("IMG_0003.MOV", "2026-01-01T08:40:00+0530")):
        db.execute("INSERT INTO stage_results(content_id,stage,version,settings,inputs,context,state,attempts,output,finished_at) "
                   "VALUES(?,'metadata','4','{}','[]','','done',1,json_object('captured_at',?),1)", (content(db, root / name), tag))
    found = {n: (i["taken"].isoformat()[11:16], i["source"], i["zone"]) for n, i in places(db).items()}
    assert found == {"DJI_20260101083000_0001_D.MP4": ("08:30", "file name", None),
                     "DJI_20269901083000_0002_D.MP4": ("03:00", "container tag", None),
                     "IMG_0003.MOV": ("08:40", "container tag", "+05:30")}


@needs_ffmpeg
def test_previews_come_from_the_picture_inside(tmp_path, pictures):
    jpeg, hevc = pictures
    exif = fixture.exif_block("Apple", "Phone", *TAKEN)
    upright = ("160,120", "red", "blue")
    for name, data in (("a.CR3", fixture.cr3("Canon", "R", *TAKEN, jpeg)), ("a.ARW", fixture.raw_with_preview("SONY", "X", jpeg)),
                       ("a.HEIC", fixture.heic(exif, hevc, (4032, 3024)))):
        assert shown(write(tmp_path / name, data), tmp_path)[:3] == upright, name
    # Turned clockwise, the red top edge ends up on the right.
    for name, data in (("b.CR3", fixture.cr3("Canon", "R", *TAKEN, jpeg, 6)), ("b.ARW", fixture.raw_with_preview("SONY", "X", jpeg, 6)),
                       ("b.HEIC", fixture.heic(exif, hevc, (4032, 3024), turn=3))):
        size, _, _, left, right = shown(write(tmp_path / name, data), tmp_path)
        assert (size, left, right) == ("120,160", "blue", "red"), name
    with pytest.raises(StageError, match="no small picture"):
        shown(write(tmp_path / "c.CR3", fixture.cr3("Canon", "R", *TAKEN, b"")), tmp_path)


@needs_ffmpeg
def test_tiled_photo_reports_its_real_size(tmp_path, db, pictures):
    root = tmp_path.resolve() / "r"
    photo = write(root / "IMG_1.HEIC", fixture.heic(fixture.exif_block("Apple", "Phone", *TAKEN), pictures[1], (4032, 3024)))
    before = snapshot(root)
    assert analyse(db, root, STAGES)["metadata"]["ran"] == 1
    data = clips.metadata(db, content(db, photo))
    assert (data["video"]["width"], data["video"]["height"], data["duration"]) == (4032, 3024, None)
    assert snapshot(root) == before


def test_rescan_applies_new_file_types(tmp_path, db):
    root = tmp_path.resolve() / "r"
    write(root / "DSC00001.HIF", b"x")
    scan(db, root)
    db.execute("UPDATE locations SET kind='unknown'")
    scan(db, root)
    assert db.execute("SELECT kind FROM locations").fetchone()[0] == "photo"


@pytest.mark.parametrize("a, b, same", [
    ("DSC00001.ARW", "DSC00001.HIF", True), ("DJI_20260101083000_0001_D.MP4", "DJI_20260101083000_0001_D.LRF", True),
    ("DJI_20260101083000_0001_D.MP4", "DJI_20260101084000_0002_D.MP4", False),
    ("VID_20260101_084000_001.mp4", "LRV_20260101_084000_001.lrv", True),
    ("IMG_0001.HEIC", "IMG_O0001.AAE", True), ("IMG_0001.DNG", "IMG_0001.MOV", True),
])
def test_companions(a, b, same):
    assert (group_key(a) == group_key(b)) is same


def test_dashcam_names_use_the_zone_of_the_closest_file(tmp_path, db):
    root = tmp_path.resolve() / "r"
    def span(start, length=60_000):
        return f"{start}_{start + length}"
    january, june, march = 1767236400000, 1780282800000, 1772334000000  # 03:00 UTC on the first of each month.
    write(root / "a/1.MP4", fixture.sony_mp4("2026-01-01T08:00:00+05:30"))
    write(root / "a/2.MP4", fixture.sony_mp4("2026-01-02T08:00:00+05:30"))
    write(root / "a/3.MP4", fixture.sony_mp4("2026-06-01T05:00:00+02:00"))
    names = {f"event-{span(january)}.jpeg": "2026-01-01T08:30:00", f".cam0001_{span(june)}.mp4": "2026-06-01T05:00:00",
             f"cam0001_{span(march)}.mp4": "2026-03-01T08:30:00",  # Nothing is close, so the usual zone is used.
             f"cam_{span(january, -5)}.mp4": None, f"cam_{span(january, 90_000_000)}.mp4": None,
             "1767236400000.jpg": None, f"cam_{span(9999999990000, 5)}.mp4": None}
    for name in names:
        write(root / "b" / name, name.encode())
    analyse(db, root, [EXIF])
    found = places(db)
    assert {n: found[n]["taken"] and found[n]["taken"].isoformat() for n in names} == names


def test_utc_names_stay_undated_without_any_known_zone(tmp_path, db):
    root = tmp_path.resolve() / "r"
    write(root / "cam_1767236400000_1767236460000.mp4", b"a")
    analyse(db, root, [EXIF])
    assert library.build(db)[0]["taken"] is None


def test_correction_survives_a_new_spelling(tmp_path, db):
    root = tmp_path.resolve() / "r"
    write(root / "a.dng", fixture.exif_block("samsung", "SM-1", "2026:01:01 08:10:00", "+05:30"))
    analyse(db, root, [EXIF])
    db.execute("INSERT INTO clock_corrections(camera,first,last,seconds,made_at) VALUES('samsung SM-1',NULL,NULL,3600,1)")
    assert library.build(db)[0]["taken"].hour == 9
