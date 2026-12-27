"""Measure the picture and sound of a video: a few numbers per moment, and no opinion about its value."""

from __future__ import annotations

import errno
import math
import sys
from array import array
from collections.abc import Iterator
from operator import mul, sub
from typing import BinaryIO

from .enumerate import LocalFiles
from .media import VIDEO_DETAILS, media_input, tool_output
from .stages import Stage, StageError, StageInput

WIDE, HIGH, RATE = 64, 36, 8000
CELLS = WIDE * HIGH
MAX_MOMENTS = 4000
# Only full pictures (key frames) are decoded, usually one or two per second. That is many times faster than playing.
# The upper half of the result is the picture in 64x36 cells. The lower half says how much fine detail each cell has.
PICTURE = (
    "[0:v:0]scale=640:360:flags=area:out_range=pc,format=gray,split[a][b];"
    f"[a]scale={WIDE}:{HIGH}:flags=area[cells];"
    f"[b]convolution=0m='0 -1 0 -1 4 -1 0 -1 0',scale={WIDE}:{HIGH}:flags=area[detail];[cells][detail]vstack[v]")
MASTERS = {0x18538067, 0x1F43B675, 0xA0}  # Segment, cluster and block group of a Matroska file.
CLUSTER_TIME, SIMPLE_BLOCK, BLOCK = 0xE7, 0xA3, 0xA1


def _exact(stream: BinaryIO, count: int) -> bytes:
    data = stream.read(count)
    if len(data) != count:
        raise EOFError
    return data


def _number(stream: BinaryIO, keep_marker: bool) -> int | None:
    """A Matroska number, whose first byte says how long it is. None means that a length is not known."""
    first = _exact(stream, 1)[0]
    length = 9 - first.bit_length()
    if length > 8:
        raise StageError("ffmpeg returned unexpected data")
    value = int.from_bytes(bytes([first]) + _exact(stream, length - 1), "big")
    if keep_marker:
        return value
    value &= (1 << 7 * length) - 1
    return None if value == (1 << 7 * length) - 1 else value


def blocks(stream: BinaryIO) -> Iterator[tuple[int, int, bytes]]:
    """Track, time in milliseconds and data of each block that FFmpeg writes."""
    cluster = 0
    try:
        while True:
            try:
                kind = _number(stream, True)
            except EOFError:
                return
            size = _number(stream, False)
            if kind in MASTERS:
                continue  # Its parts follow and are read as if they stood alone.
            if size is None or size > 1_000_000:
                raise StageError("ffmpeg returned unexpected data")
            data = _exact(stream, size)
            if kind == CLUSTER_TIME:
                cluster = int.from_bytes(data, "big")
            elif kind in (SIMPLE_BLOCK, BLOCK) and len(data) > 4 and data[0] & 0x80:
                yield data[0] & 0x7F, cluster + int.from_bytes(data[1:3], "big", signed=True), data[4:]
    except EOFError as error:
        raise StageError("ffmpeg stopped too early") from error


def _level(samples: array) -> int:
    """Loudness in decibels below the loudest possible sound."""
    power = sum(map(mul, samples, samples)) / len(samples) / 32768**2
    return round(10 * math.log10(power)) if power > 1e-9 else -90


def _measure(job: StageInput, sound: bool) -> tuple[dict, float]:
    """The numbers, and how many seconds of the video FFmpeg has read at least."""
    length = job.inputs["metadata"]["duration"]
    step = max(0.45, length / MAX_MOMENTS)  # Long recordings get fewer moments, so that results stay small.
    moments: dict[str, list[int]] = {name: [] for name in ("at", "brightest", "contrast", "change", "detail")}
    levels: list[int] = []
    block = round(RATE * max(1.0, length / MAX_MOMENTS))
    waiting, before, last = array("h"), None, -1e9
    picture = gap = heard = 0.0  # The last full picture, the longest time between two of them, and the end of the sound.
    arguments = [
        "-nostdin", "-discard:v", "nokey", "-skip_frame", "nokey", *media_input(job.path), "-filter_complex", PICTURE,
        "-map", "[v]", "-c:v", "rawvideo", "-fps_mode", "passthrough",
        *(["-map", "0:a:0", "-c:a", "pcm_s16le", "-ac", "1", "-ar", str(RATE)] if sound else []),
        "-map_metadata", "-1", "-map_chapters", "-1", "-f", "matroska", "pipe:1"]
    with tool_output("ffmpeg", arguments, timeout=600 + 2 * length) as stream:
        for track, at, data in blocks(stream):
            job.tick(min(at / 1000 / length, 1.0))
            if track == 2:
                part = array("h", data[:len(data) // 2 * 2])
                if sys.byteorder == "big":
                    part.byteswap()
                waiting += part
                heard = max(heard, at / 1000 + len(part) / RATE)
                while len(waiting) >= block:
                    levels.append(_level(waiting[:block]))
                    del waiting[:block]
                continue
            if len(data) != 2 * CELLS:
                raise StageError("ffmpeg returned unexpected data")
            gap, picture = max(gap, at / 1000 - picture), max(picture, at / 1000)
            if at / 1000 - last < step:
                continue
            last, cells = at / 1000, data[:CELLS]
            moments["at"].append(at)
            moments["brightest"].append(max(cells))
            moments["contrast"].append(max(cells) - min(cells))
            # The strongest change of any cell, so that something small that moves is noticed.
            moments["change"].append(max(map(abs, map(sub, cells, before))) if before else 0)
            moments["detail"].append(sorted(data[CELLS:])[-CELLS // 50])
            before = cells
    if len(waiting) >= RATE // 10:
        levels.append(_level(waiting))
    if not moments["at"]:
        raise StageError("no full picture could be decoded")
    # Without sound, the end can only be guessed: the next full picture would have come after it.
    return ({**moments, "duration": length, "sound": {"seconds": block / RATE, "levels": levels} if sound else None},
            max(heard, picture + 1.5 * gap))


def _whole(job: StageInput, sound: bool) -> dict:
    """Measure again if the end is missing. If it was the drive, OSError leaves the video for a later run.

    FFmpeg reports no error if a network drive stops answering while it reads. A video that really ends there, or is
    really damaged, gives the same answer twice.
    """
    def attempt() -> tuple[dict | StageError, float | None]:
        try:
            return _measure(job, sound)
        except StageError as error:
            return error, None

    result, end = attempt()
    if end is None or end < job.inputs["metadata"]["duration"] - 1.5:
        LocalFiles().open(job.path).close()
        first, (result, end) = end, attempt()
        if end != first and (end is None or end < job.inputs["metadata"]["duration"] - 1.5):
            raise OSError(errno.EIO, "the file could not be read to its end")
    if isinstance(result, StageError):
        raise result
    return result


def _look(job: StageInput) -> dict:
    known = job.inputs["metadata"]
    if not known["video"] or not known["duration"]:
        raise StageError("the file has no picture or its length is not known")
    if not known["audio"]:
        return {**_whole(job, False), "sound_state": "none"}
    try:
        return {**_whole(job, True), "sound_state": "measured"}
    except StageError:
        # The picture may still be readable. Sound that could not be measured must never count as silence.
        return {**_whole(job, False), "sound_state": "unknown"}


LOOK = Stage("footage", "1", _look, frozenset({"video"}), needs=("metadata",), slow=True)
LOOK_STAGES = [VIDEO_DETAILS, LOOK]
