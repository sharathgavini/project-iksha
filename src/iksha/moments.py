"""Find moments by what a picture shows, with a model that puts pictures and words into one space.

Iksha keeps one row of numbers per moment. A search compares the numbers of the words with all of them.
"""

from __future__ import annotations

import base64
import json
import math
import sqlite3
import sys
from array import array
from concurrent.futures import ThreadPoolExecutor

from .footage import blocks
from .media import VIDEO_DETAILS, media_input, tool_output
from .providers import Frame, PictureRequest, Provider, ask
from .stages import Stage, StageError, StageInput, canonical

EVERY, MOST = 4.0, 1200  # Seconds between two moments, and moments per recording.
BATCH, READERS = 16, 4
FULL = 32767


def still(path: str, time: float, side: int = 256) -> Frame | None:
    """The last full picture before a time, with its true time. Only that part of the file is read."""
    # The shorter side gets the wanted size, because models look at a square.
    scale = f"scale='if(gt(iw,ih),-2,{side})':'if(gt(iw,ih),{side},-2)'"
    with tool_output("ffmpeg", [
        "-nostdin", "-noaccurate_seek", "-copyts", "-ss", f"{time:.3f}", "-discard:v", "nokey", "-skip_frame", "nokey",
        *media_input(path), "-map", "0:v:0", "-frames:v", "1", "-map_metadata", "-1", "-map_chapters", "-1", "-vf", scale,
        "-pix_fmt", "yuvj420p", "-c:v", "mjpeg", "-q:v", "4", "-f", "matroska", "pipe:1"], timeout=60) as stream:
        first = next(blocks(stream), None)
        stream.read()  # The rest of the container, so that FFmpeg can end normally.
    return Frame(first[1] / 1000, first[2]) if first and first[2].startswith(b"\xff\xd8") else None


def _pack(rows: list[list[float]]) -> str:
    """Rows of length 1 as whole numbers, which takes a quarter of the space."""
    out = array("h")
    for row in rows:
        length = math.hypot(*row)
        if not length:
            raise StageError("the provider returned an empty vector")
        out.extend(round(v / length * FULL) for v in row)
    if sys.byteorder == "big":
        out.byteswap()
    return base64.b64encode(out).decode()


def _unpack(text: str) -> array:
    out = array("h", base64.b64decode(text))
    if sys.byteorder == "big":
        out.byteswap()
    return out


def stage(provider: Provider, every: float = EVERY, most: int = MOST) -> Stage:
    info = provider.info

    def run(job: StageInput) -> dict:
        known = job.inputs["metadata"]
        length = known["duration"]
        if not length or not known["video"]:
            raise StageError("the file has no picture or its length is not known")
        count = max(1, min(most, math.ceil(length / every)))
        wanted = [(n + 0.5) * length / count for n in range(count)]
        times, rows, problem = [], [], None

        def take(time: float) -> Frame | StageError | None:
            try:
                return still(job.path, time)
            except StageError as error:
                return error

        with ThreadPoolExecutor(READERS) as pool:
            for start in range(0, count, BATCH):
                frames = []
                for found in pool.map(take, wanted[start:start + BATCH]):
                    if isinstance(found, StageError):
                        problem = found
                    # Two wanted times can lead to the same full picture.
                    elif found and (not times or found.time > times[-1]):
                        frames.append(found)
                        times.append(found.time)
                if frames:
                    rows += ask(provider, PictureRequest(tuple(frames), ()))["vectors"]
                job.tick(min((start + BATCH) / count, 1.0))
        if not rows:
            raise problem or StageError("no full picture could be decoded")
        if len({len(row) for row in rows}) != 1:
            raise StageError("the provider returned vectors of different lengths")
        return {"at": times, "vectors": _pack(rows), "dimensions": len(rows[0]), "duration": length}

    return Stage("moments", "1", run, frozenset({"video"}), {
        "provider": info.name, "revision": info.revision, "identity": info.identity, "every": every, "most": most},
        needs=("metadata",), slow=True)


def stages(provider: Provider) -> list[Stage]:
    return [VIDEO_DETAILS, stage(provider)]


def search(db: sqlite3.Connection, provider: Provider, words: str, only: set[int] | None = None,
           limit: int = 40, spread: int = 200) -> list[dict]:
    """Time ranges that fit the words best. There is always a best one, even if nothing really fits."""
    wanted = ask(provider, PictureRequest((), (words,)))["vectors"][0]
    needle = list(_unpack(_pack([wanted])))
    step = stage(provider)
    scored = []
    # Only results of exactly this model and setting are compared. Numbers of different models do not fit together.
    for row in db.execute(
        "SELECT content_id, output FROM stage_results s WHERE stage=? AND version=? AND settings=? AND state='done' "
        "AND EXISTS(SELECT 1 FROM locations l WHERE l.content_id=s.content_id AND l.state='present')",
        (step.name, step.version, canonical(step.settings))):
        if only is not None and row["content_id"] not in only:
            continue
        data = json.loads(row["output"])
        size, rows = data["dimensions"], _unpack(data["vectors"])
        if size == len(needle):
            scores = array("d", (math.sumprod(needle, rows[i:i + size]) / FULL**2 for i in range(0, len(rows), size)))
            scored.append((row["content_id"], data["duration"], data["at"], scores))
    every = sorted(s for *_, scores in scored for s in scores)
    if not every:
        return []
    # The scores have no fixed meaning. So a moment counts if it stands out: it lies nearer to the best than to an ordinary one.
    least = max(every[-spread:][0], (every[-1] + every[len(every) // 2]) / 2)
    out = {}
    for content_id, length, times, scores in scored:
        for found in _ranges(times, scores, least, length):
            out[(content_id, found["start"])] = {"content_id": content_id, **found}  # The same time twice says nothing new.
    return sorted(out.values(), key=lambda r: (-r["score"], r["content_id"], r["start"]))[:limit]


def _ranges(times: list[float], scores: array, least: float, length: float) -> list[dict]:
    """Neighbouring moments that fit become one range. Its ends lie halfway to the next moment, so they are estimates."""
    out, first = [], None
    for i, score in enumerate(scores):
        first = first if first is not None else i if score >= least else None
        # A range also ends before a long gap, because nothing was seen there.
        if first is not None and (i + 1 == len(scores) or scores[i + 1] < least or times[i + 1] - times[i] > 3 * EVERY):
            last = i
            peak = max(range(first, i + 1), key=scores.__getitem__)
            start = (times[first - 1] + times[first]) / 2 if first else 0.0
            end = (times[last] + times[last + 1]) / 2 if last + 1 < len(times) else length
            start = max(start, times[first] - EVERY)  # Long recordings have fewer moments. Do not claim more than was seen.
            out.append({"start": round(start, 3), "end": round(max(min(end, times[last] + EVERY, length), start), 3),
                        "best": times[peak], "score": round(scores[peak], 4)})
            first = None
    return out
