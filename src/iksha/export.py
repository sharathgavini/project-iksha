"""Save clips as new video files that can be posted. The recordings are only read, and no file is ever replaced."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import uuid
from collections import Counter
from pathlib import Path

from . import clips, paths
from .content import LocalFiles, signature
from .media import media_input, parse_probe, run_tool, tool_output
from .progress import Progress
from .stages import StageError

SETTINGS = "export.json"
MOST = 500  # Clips in one go.
LIMIT = 3 * 3600  # Seconds for one clip.
OWN_APP = (".insv", ".360", ".osv", ".braw", ".r3d")  # Two round pictures, or raw video. Only the program of the camera makes a normal video of it.
SIZE = "min(1,min(3840/max(iw,ih),sqrt(3840*2160/(iw*ih))))"  # At most 4K, because many phones cannot play more.
HDR = {"PQ": "smpte2084", "HLG": "arib-std-b67"}


def folder(state: str | Path) -> str:
    """Where the last clips went, or a first suggestion."""
    try:
        saved = json.loads(Path(state, SETTINGS).read_text("utf-8"))["folder"]
        if isinstance(saved, str) and os.path.isabs(saved):
            return saved
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return str(Path.home() / ("Movies" if sys.platform == "darwin" else "Videos") / "Iksha clips")


def prepare(db: sqlite3.Connection, state: str | Path, target: str) -> str:
    """Check the folder, make it if only its last part is missing, and remember it. Never inside the library."""
    def check(path: str) -> None:
        if paths.inside(os.fspath(state), path):
            raise paths.PathError("choose another folder; this one belongs to Iksha itself")
        for row in db.execute("SELECT path FROM roots"):
            if paths.inside(paths.text(row[0]), path):
                raise paths.PathError(f"choose a folder outside your library; this one is in {paths.show(row[0])}")

    check(target)
    try:
        os.mkdir(target)
    except FileExistsError:
        pass
    except OSError as error:
        raise paths.PathError(f"cannot make the folder {paths.show(target)}: {error.strerror or error}") from error
    target = paths.resolve_root(target)
    check(target)
    saved = Path(state, SETTINGS)
    part = saved.with_suffix(".part")
    part.write_text(json.dumps({"folder": target}), "utf-8")
    os.replace(part, saved)
    return target


def export(db: sqlite3.Connection, progress: Progress, numbers: list[int], target: str) -> dict:
    wanted = {c["clip_id"]: c for c in clips.listing(db, limit=-1)}
    chosen = [wanted[n] for n in dict.fromkeys(numbers) if n in wanted]
    problems: Counter[str] = Counter()
    if gone := len(set(numbers)) - len(chosen):
        problems["the clip was removed"] = gone
    progress.start("Saving clips as video files", len(chosen), sum(_micros(c) for c in chosen), speed=False)
    done = 0
    for clip in chosen:
        if progress.expired():
            break
        before = progress.read
        try:
            _one(db, progress, clip, target)
            done += 1
        except StageError as error:
            problems[str(error)] += 1
        progress.add(_micros(clip) - (progress.read - before), files=1)
    return {"new": done, "problems": sum(problems.values()), "folder": paths.show(target),
            "notes": [f"{n} not saved: {text}." for text, n in problems.items()]}


def _micros(clip: dict) -> int:
    return round((clip["end"] - clip["start"]) * clips.MICRO)


def _one(db: sqlite3.Connection, progress: Progress, clip: dict, target: str) -> None:
    source = clip["source"]
    if source["state"] != "ready":
        raise StageError("the recording is missing or was replaced; see the Clips page")
    row = db.execute("SELECT * FROM locations WHERE location_id=?", (source["location_id"],)).fetchone()
    path = paths.text(row["path"])
    if path.lower().endswith(OWN_APP):
        raise StageError("a 360 or raw recording needs the program of its camera")
    _check(path, row)
    data = clips.metadata(db, clip["content_id"]) or {}
    if not data.get("video"):
        raise StageError("the recording has no moving picture")
    length = clip["end"] - clip["start"]
    part = os.path.join(target, f".iksha-{uuid.uuid4().hex}.part")
    try:
        with tool_output("ffmpeg", [*_command(path, data, clip["start"], length), "file:" + part], LIMIT) as out:
            begin, size = progress.read, _micros(clip)
            for line in iter(lambda: out.readline(1000), b""):
                name, _, value = line.strip().partition(b"=")
                if name == b"out_time_us":
                    now = min(int(value), size) if value.isdigit() else 0
                    progress.add(max(0, begin + now - progress.read))  # Also notices when someone pressed Stop.
        _check(path, row)
        made = parse_probe(run_tool("ffprobe", ["-print_format", "json", "-show_format", "-show_streams", *media_input(part)]))
        if not made["video"] or abs((made["duration"] or 0) - length) > max(0.5, 2 / (data["video"].get("frame_rate") or 30)):
            raise StageError("the new file was not complete, so it was not kept")
        _publish(part, target, _name(clip, path))
    finally:
        if os.path.exists(part):  # Only this unfinished file, which has a name of its own.
            os.unlink(part)


def _check(path: str, row: sqlite3.Row) -> None:
    try:
        with LocalFiles().open(path) as handle:
            now = signature(LocalFiles().fstat(handle))
    except OSError as error:
        raise StageError("the recording cannot be reached now; is its drive connected?") from error
    if now != (row["size"], row["mtime_ns"], row["ctime_ns"]):
        raise StageError("the recording changed; scan its folder again")


def _command(path: str, data: dict, start: float, length: float) -> list[str]:
    """H.264 with AAC plays nearly everywhere. HDR needs H.265, because its colours would look grey otherwise."""
    *options, flag, source = media_input(path)
    hdr = HDR.get(data["video"].get("hdr"))
    if hdr:
        codec = ["-c:v", "libx265", "-crf", "18", "-preset", "fast", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1", "-color_primaries", "bt2020",
                 "-color_trc", hdr, "-colorspace", "bt2020nc",
                 "-x265-params", f"log-level=error:colorprim=bt2020:transfer={hdr}:colormatrix=bt2020nc"]
    else:
        codec = ["-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p"]
    many = ((data.get("audio") or {}).get("channels") or 0) > 2
    # No metadata is copied: it can hold the place of your home and the number of the camera.
    return ["-nostdin", "-n", "-progress", "pipe:1", *options, "-threads", "0", "-ss", f"{start:.6f}", flag, source, "-t", f"{length:.6f}",
            "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1",
            "-vf", f"scale='trunc(iw*{SIZE}/2)*2':'trunc(ih*{SIZE}/2)*2':flags=lanczos", *codec,
            "-c:a", "aac", "-b:a", "256k", *(["-ac", "2"] if many else []), "-movflags", "+faststart", "-f", "mp4"]


def _name(clip: dict, path: str) -> str:
    def time(value: float) -> str:
        return f"{int(value) // 60}.{int(value) % 60:02d}"

    words = f"{Path(path).stem[:80]} {time(clip['start'])}-{time(clip['end'])} {' '.join(clip['labels'])[:60]}"
    return " ".join("".join(c if c.isalnum() or c in " -_." else "_" for c in words).split()).strip(". ")


def _publish(part: str, target: str, name: str) -> None:
    """Give the finished file its name. A name that is taken gets a number, so nothing is replaced."""
    for number in range(1, 10_000):
        final = os.path.join(target, f"{name}{f' ({number})' if number > 1 else ''}.mp4")
        try:
            open(final, "xb").close()  # Takes the name. Fails if anything has it already.
        except FileExistsError:
            continue
        try:
            os.replace(part, final)
        except OSError:
            os.unlink(final)  # The empty file from above.
            raise
        return
    raise StageError("too many files with this name")
