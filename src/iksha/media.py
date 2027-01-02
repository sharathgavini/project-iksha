"""Read media with FFmpeg tools: bounded, offline and without trusting their input or output."""

from __future__ import annotations

import json
import math
import os
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from . import containers
from .exif import EXIF
from .stages import BUILT_IN, Stage, StageError, StageInput, StageUnavailable

# Playlist formats such as HLS or concat are left out, because they can point at other files or hosts.
# So is image2, which trusts the extension and expands patterns such as %03d in file names.
FORMATS = ("mov,matroska,webm,avi,mpegts,mpeg,mxf,wav,mp3,flac,ogg,aac,aiff,asf,"
           "jpeg_pipe,png_pipe,gif,tiff_pipe,bmp_pipe,webp_pipe")
# One decoder thread keeps background work from taking over the computer.
SAFE_INPUT = ["-threads", "1", "-protocol_whitelist", "file", "-format_whitelist", FORMATS]
# FFmpeg would open a photo by its extension, with a reader that expands patterns in file names and is not allowed
# here. So photos are recognised by their first bytes.
PICTURES = ((b"\xff\xd8\xff", "jpeg_pipe"), (b"\x89PNG", "png_pipe"), (b"GIF8", "gif"), (b"II*\0", "tiff_pipe"),
            (b"MM\0*", "tiff_pipe"), (b"BM", "bmp_pipe"))
PREVIEW_WIDTH = 480
MAX_OUTPUT = 4_000_000


class ToolMissing(StageUnavailable):
    """An optional external program is not installed. Everything else keeps working."""


own_tools: Path | None = None  # Where the setup puts FFmpeg. One program uses one state folder.


def use_tools(state: str | Path) -> None:
    global own_tools
    own_tools = Path(os.path.abspath(state), "ffmpeg")


def tool(name: str) -> str:
    """A program that is installed on this computer comes first, then the one from the setup."""
    found = os.environ.get(f"IKSHA_{name.upper()}") or shutil.which(name)
    if not found and own_tools and (own := own_tools / (name + (".exe" if os.name == "nt" else ""))).is_file():
        found = str(own)
    if not found:
        raise ToolMissing(f"{name} is not installed")
    return found


def run_tool(name: str, arguments: list[str], timeout: float = 60) -> bytes:
    """Run a tool without a shell, with limits on time and output."""
    with tool_output(name, arguments, timeout) as stream:
        output = stream.read(MAX_OUTPUT + 1)
        if len(output) > MAX_OUTPUT:
            raise StageError(f"{name} produced too much output")
    return output


def _stop(process: subprocess.Popen) -> None:
    """Stop a tool and everything that it started. Some installers put a small program in front of FFmpeg."""
    if process.poll() is None:
        if os.name == "nt":
            subprocess.run([Path(os.environ["SYSTEMROOT"], "System32", "taskkill.exe"), "/F", "/T", "/PID", str(process.pid)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    process.kill()


@contextmanager
def tool_output(name: str, arguments: list[str], timeout: float) -> Iterator[BinaryIO]:
    """The output of a tool while it runs. The tool ends with the block, and its failure is raised there."""
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            [tool(name), "-v", "error", *arguments], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
            start_new_session=True)  # Its own group, so that _stop can reach all of it.
        expired = threading.Event()

        def stop() -> None:
            expired.set()
            _stop(process)

        timer = threading.Timer(timeout, stop)
        timer.start()
        try:
            broken = None
            try:
                yield process.stdout
            except StageError as error:  # The tool's own message is more useful, if it failed.
                broken = error
            try:
                code = process.wait(timeout=2 if broken else None)
            except subprocess.TimeoutExpired:  # It still runs, so the problem is not its own.
                raise broken from None
        finally:
            timer.cancel()
            _stop(process)
            process.wait()
            process.stdout.close()
        if code:
            if expired.is_set():
                raise StageError(f"{name} took longer than {timeout:.0f} seconds")
            errors.seek(0)
            lines = errors.read(2000).decode("utf-8", "replace").strip().splitlines()
            # The tool repeats the path at the start of its message. Paths do not belong in shared results.
            raise StageError(lines[-1].rsplit(": ", 1)[-1][:200] if lines else f"{name} failed")
        if broken:
            raise broken


def source(path: str) -> str:
    """Input argument that cannot be read as an option or as a network address."""
    return "file:" + path


def media_input(path: str) -> list[str]:
    """Arguments that open one local file and nothing else."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(12)
    except OSError as error:
        raise StageError(f"cannot read the file: {error.strerror or error}") from error
    kind = next((name for magic, name in PICTURES if head.startswith(magic)), None)
    if head[:4] == b"RIFF" and head[8:] == b"WEBP":
        kind = "webp_pipe"
    return [*SAFE_INPUT, *(["-f", kind] if kind else []), "-i", source(path)]


TURNS = {0: "", 90: "transpose=1,", 180: "hflip,vflip,", 270: "transpose=2,"}


def _reader(handle) -> containers.Read:
    def read(at: int, length: int) -> bytes:
        if at < 0 or length > containers.MAX_PICTURE:
            raise containers.Broken("value lies outside the file")
        handle.seek(at)
        data = handle.read(length)
        if len(data) != length:
            raise containers.Broken("value lies outside the file")
        return data
    return read


def _tiled(handle, size: int) -> tuple[int, int] | None:
    """Size of a HEIC photo that consists of tiles. FFmpeg would report or show a single tile."""
    read = _reader(handle)
    try:
        if containers.brand(read) not in containers.HEIF_BRANDS:
            return None
        info = containers.heif(read, size)
        return (info.size(info.primary) or (0, 0)) if info.tiled else None
    except (ValueError, struct.error):
        return None


@contextmanager
def picture_input(path: str) -> Iterator[tuple[list[str], str]]:
    """Arguments that open one picture, and a filter that turns it upright.

    Raw and HEIC files carry a smaller ordinary picture, which is used instead of decoding the original.
    """
    try:
        with open(path, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            found = containers.embedded_picture(_reader(handle), size)
            unsupported = found is None and (_tiled(handle, size) or containers.brand(_reader(handle)) == b"crx ")
    except OSError as error:
        raise StageError(f"cannot read the file: {error.strerror or error}") from error
    if unsupported:
        raise StageError("this file has no small picture inside, so no preview can be made")
    if found is None:
        yield media_input(path), ""
        return
    kind, data, turn = found
    with tempfile.TemporaryDirectory(prefix="iksha-") as folder:
        copy = Path(folder) / "picture"
        copy.write_bytes(data)
        yield ["-noautorotate", "-threads", "1", "-protocol_whitelist", "file", "-format_whitelist", kind,
               "-f", kind, "-i", source(str(copy))], TURNS[turn]


def _float(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return round(number, 6) if math.isfinite(number) and abs(number) < 1e9 else None


def _rate(value: object) -> float | None:
    top, _, bottom = str(value).partition("/")
    a, b = _float(top), _float(bottom or "1")
    return round(a / b, 3) if a and b else None


def _whole(value: object) -> int | None:
    number = _float(value)
    return int(number) if number is not None and 0 <= number < 1e6 else None


def _text(value: object) -> str | None:
    return value[:200] if isinstance(value, str) and value.strip() else None


def parse_probe(raw: bytes) -> dict:
    """Keep known fields with checked types. Everything in the file is untrusted."""
    try:
        data = json.loads(raw)
        streams, container = data["streams"], data["format"]
        if not isinstance(streams, list) or not isinstance(container, dict) or not all(
                isinstance(s, dict) for s in streams):
            raise TypeError
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise StageError("ffprobe returned unexpected data") from error
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video and not (_whole(video.get("width")) and _whole(video.get("height"))):
        raise StageError("the picture has no size, so the file is probably damaged")
    if video is None and audio is None:
        raise StageError("no picture or sound found")
    still = str(container.get("format_name")).endswith(("_pipe", "tiled HEIF"))
    tags = container.get("tags") if isinstance(container.get("tags"), dict) else {}
    tags = {str(k).lower(): v for k, v in tags.items()}
    out = {
        "duration": None if still else _float(container.get("duration")), "start_time": _float(container.get("start_time")),
        "format": _text(container.get("format_name")),
        "camera_make": _text(tags.get("com.apple.quicktime.make") or tags.get("com.android.manufacturer") or tags.get("make")),
        "camera_model": _text(tags.get("com.apple.quicktime.model") or tags.get("com.android.model") or tags.get("model")),
        # Many cameras write local time here and still mark it as UTC, so it is kept as written.
        "captured_at": _text(tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time")),
        "captured_at_source": "container tag, time zone not verified",
        "location": _text(tags.get("com.apple.quicktime.location.iso6709") or tags.get("location")),
        "video": None, "audio": None,
    }
    if out["captured_at"] is None:
        out["captured_at_source"] = None
    if video:
        rotation = next((_float(d.get("rotation")) for d in video.get("side_data_list") or []
                         if isinstance(d, dict) and "rotation" in d), None)
        nominal, average = _rate(video.get("r_frame_rate")), _rate(video.get("avg_frame_rate"))
        out["video"] = {
            "codec": _text(video.get("codec_name")), "width": _whole(video.get("width")),
            "height": _whole(video.get("height")), "frame_rate": average or nominal,
            "variable_frame_rate": bool(nominal and average and abs(nominal - average) > 0.01 * nominal),
            "rotation": rotation, "pixel_format": _text(video.get("pix_fmt")),
            "hdr": {"smpte2084": "PQ", "arib-std-b67": "HLG"}.get(str(video.get("color_transfer"))),
        }
    if audio:
        out["audio"] = {"codec": _text(audio.get("codec_name")), "channels": _whole(audio.get("channels")),
                        "sample_rate": _whole(audio.get("sample_rate"))}
    return out


def _probe(job: StageInput) -> dict:
    if (tiles := _tiled(job.file, job.size)) is not None:
        return parse_probe(json.dumps({"format": {"format_name": "tiled HEIF"}, "streams": [
            {"codec_type": "video", "codec_name": "hevc", "width": tiles[0], "height": tiles[1]}]}).encode())
    return parse_probe(run_tool("ffprobe", [
        "-print_format", "json", "-show_format", "-show_streams", *media_input(job.path)]))


# Raw photos need another tool, so they are not probed.
METADATA = Stage("metadata", "4", _probe, frozenset({"video", "audio", "photo"}))
STAGES = [*BUILT_IN, METADATA, EXIF]
# Dates and cameras of photos need no other program, which saves hours in a large library.
VIDEO_DETAILS = replace(METADATA, kinds=frozenset({"video", "audio"}))
DATE_STAGES = [EXIF, VIDEO_DETAILS]


class Previews:
    """Small JPEG previews on local storage. They can always be deleted and made again."""

    def __init__(self, state: str | Path, max_bytes: int = 500_000_000, min_free: int = 1_000_000_000, workers: int = 2):
        self.folder, self.max_bytes, self.min_free = Path(state) / "previews", max_bytes, min_free
        self._slots = threading.Semaphore(workers)
        self._lock = threading.Lock()

    def path(self, digest: bytes, at: float | None = None) -> Path:
        return self.folder / f"{digest.hex()}-{PREVIEW_WIDTH}{'' if at is None else f'-{round(at * 1000)}'}.jpg"

    def get(self, digest: bytes, path: str, duration: float | None, at: float | None = None) -> bytes:
        """Return the preview, or the picture at a time. The caller has already checked the path and the time."""
        target = self.path(digest, at)
        try:
            data = target.read_bytes()
            os.utime(target)  # Marks it as recently used.
            return data
        except FileNotFoundError:
            pass
        with self._slots:
            seek = ["-ss", f"{min(1.0, duration / 10) if at is None else at:.3f}"] if duration else []
            with picture_input(path) as (opened, upright):
                data = run_tool("ffmpeg", [
                    "-nostdin", *seek, *opened, "-map", "0:v:0", "-frames:v", "1", "-an",
                    "-vf", f"{upright}scale='min({PREVIEW_WIDTH},iw)':-2", "-f", "mjpeg", "-threads", "1", "pipe:1"], timeout=30)
            if not data.startswith(b"\xff\xd8"):
                raise StageError("no preview could be made")
            self._save(target, data)
        return data

    def _save(self, target: Path, data: bytes) -> None:
        with self._lock:
            self.folder.mkdir(mode=0o700, exist_ok=True)
            if shutil.disk_usage(self.folder).free < self.min_free:
                return  # Still shown once, but the disk is left alone.
            handle, temporary = tempfile.mkstemp(dir=self.folder)
            with os.fdopen(handle, "wb") as out:
                out.write(data)
            os.replace(temporary, target)
            kept = sorted(((f.stat().st_mtime_ns, f.stat().st_size, f) for f in self.folder.iterdir()), reverse=True)
            total = 0
            for _, size, file in kept:
                total += size
                if total > self.max_bytes:
                    file.unlink(missing_ok=True)
