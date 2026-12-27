"""Write down what people say in a recording, with a model that turns sound into timed words."""

from __future__ import annotations

import errno
import io
import json
import math
import sqlite3
import threading
import wave
from array import array
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass

from . import find, library
from .enumerate import LocalFiles
from .media import VIDEO_DETAILS, media_input, tool_output
from .providers import Provider, TranscriptRequest, ask
from .stages import Stage, StageError, StageInput, canonical

PIECE, OVERLAP = 300.0, 5.0  # Seconds. A piece is read with some more on both sides, so that no word is cut in two.
RATE, MAX_SOUND = 16000, 10_000_000
NEAR = 10.0  # Seconds between two segments that may share the words of a search.


def _wav(samples: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(samples)
    return out.getvalue()


def _seconds(wav: bytes) -> float:
    with wave.open(io.BytesIO(wav)) as file:
        return file.getnframes() / RATE


def sound(path: str, start: float, length: float) -> bytes:
    """A part of the sound as WAV: 16 kHz, one channel, 16 bit. It is shorter if the sound ends earlier."""
    with tool_output("ffmpeg", [
        "-nostdin", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", *media_input(path), "-map", "0:a:0", "-vn",
        # Sound can begin after the picture or have gaps. Without silence in their place, all later times would be wrong.
        "-af", "aresample=async=1:first_pts=0",
        "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"], timeout=120 + 2 * length) as stream:
        samples = stream.read(MAX_SOUND + 1)
        if len(samples) > MAX_SOUND:
            raise StageError("ffmpeg produced too much sound")
    return _wav(samples[:len(samples) // 2 * 2])  # The header of FFmpeg itself has a wrong length in a pipe.


def _listen(path: str, start: float, length: float) -> bytes:
    """Read a part again if anything is wrong. If it was the drive, OSError leaves the recording for a later run."""
    try:
        wav = sound(path, start, length)
    except StageError:
        LocalFiles().open(path).close()
        wav = sound(path, start, length)  # The drive may have been away for a moment only.
    if _seconds(wav) < length - 1:
        # FFmpeg reports no error if the drive stops answering while it reads. Only sound that really ends here ends twice.
        LocalFiles().open(path).close()
        first, wav = wav, sound(path, start, length)
        if _seconds(wav) < length - 1 and len(wav) != len(first):
            raise OSError(errno.EIO, "the file could not be read to its end")
    return wav


def _middle(part: dict) -> float:
    return (part["start"] + part["end"]) / 2


def _same(a: dict, b: dict) -> bool:
    return a["start"] <= _middle(b) <= a["end"] or b["start"] <= _middle(a) <= b["end"]


def _join(pieces: list[list[dict]], every: float) -> list[dict]:
    """A segment belongs to the piece that holds its middle.

    Two pieces can hear the same words at slightly different times. Then both or neither would keep them,
    so segments at a border are compared: the longer one stays, and one that nobody kept is taken after all.
    """
    out, before = [], []
    for number, heard in enumerate(pieces):
        start = number * every
        end = start + every if number + 1 < len(pieces) else math.inf
        kept = [s for s in heard if (start <= _middle(s) or not number) and _middle(s) < end]
        if number:
            for part in list(kept):
                rivals = [s for s in out[-20:] if _same(s, part)]
                if rivals and part["end"] - part["start"] > sum(s["end"] - s["start"] for s in rivals):
                    out = [s for s in out if s not in rivals]
                elif rivals:
                    kept.remove(part)
            near = [s for s in before if start <= _middle(s) < start + 1] + [s for s in heard if start - 1 <= _middle(s) < start]
            for part in near:
                if not any(_same(s, part) for s in (*out[-20:], *kept)):
                    kept.append(part)
        out += sorted(kept, key=lambda s: s["start"])
        before = heard
    return sorted(out, key=lambda s: s["start"])


def stage(provider: Provider) -> Stage:
    info, every, overlap = provider.info, PIECE, OVERLAP

    def run(job: StageInput) -> dict:
        known = job.inputs["metadata"]
        length = known["duration"]
        if not known["audio"]:
            return {"segments": [], "duration": length or 0.0}
        if not length:
            raise StageError("the length of the file is not known")
        pieces, count = [], max(1, math.ceil(length / every))
        for number in range(count):
            start = max(0.0, number * every - overlap)
            wav = _listen(job.path, start, min((number + 1) * every + overlap, length) - start)
            seconds = _seconds(wav)
            found = ask(provider, TranscriptRequest(wav, seconds))["segments"] if seconds else []
            pieces.append([{"start": min(round(start + s["start"], 3), length), "end": min(round(start + s["end"], 3), length),
                            "text": text} for s in found if (text := s["text"].strip())])
            job.tick((number + 1) / count)
        return {"segments": _join(pieces, every), "duration": length}

    return Stage("speech", "1", run, frozenset({"video", "audio"}), {
        "provider": info.name, "revision": info.revision, "identity": info.identity, "piece": every, "overlap": overlap},
        needs=("metadata",), slow=True)


def stages(provider: Provider) -> list[Stage]:
    return [VIDEO_DETAILS, stage(provider)]


@dataclass(frozen=True, slots=True)
class Told:
    """One transcript, ready to be searched."""
    times: array  # Start and end of each segment.
    texts: list[str]
    plain: str  # All segments, one per line, in the form that searches use.
    lines: array  # Where each of them begins.


class Index:
    """The transcripts of one model, kept in memory between searches."""

    def __init__(self):
        self._known: dict[int, Told] = {}
        self._lock = threading.Lock()

    def refresh(self, db: sqlite3.Connection, step: Stage) -> dict[int, Told]:
        """The newest transcript of each recording that is present. Only results of exactly this model and setting."""
        with self._lock:
            newest, present = {}, set()
            for number, content_id, here in db.execute(
                    "SELECT result_id, content_id, EXISTS(SELECT 1 FROM locations l WHERE l.content_id=r.content_id AND l.state='present') "
                    "FROM stage_results r WHERE stage=? AND version=? AND settings=? AND state='done' ORDER BY result_id",
                    (step.name, step.version, canonical(step.settings))):
                newest[content_id] = number
                if here:
                    present.add(content_id)
            # A finished result never changes, so its number is enough to recognise it.
            self._known = {n: self._known.get(n) or self._load(db, n) for n in newest.values()}
            return {content_id: self._known[n] for content_id, n in newest.items() if content_id in present}

    @staticmethod
    def _load(db: sqlite3.Connection, number: int) -> Told:
        segments = json.loads(db.execute("SELECT output FROM stage_results WHERE result_id=?", (number,)).fetchone()[0])["segments"]
        times, lines, parts, at = array("d"), array("q"), [], 0
        for segment in segments:
            times.extend((segment["start"], segment["end"]))
            text = find.plain(segment["text"])
            if (whole := find.plain(segment["text"].lower())) != text:
                text += " " + whole  # Models write iPhone and GoPro, but people also type iphone and gopro.
            lines.append(at)
            parts.append(f" {text}\n")
            at += len(parts[-1])
        return Told(times, [s["text"] for s in segments], "".join(parts), lines)


def _matches(told: Told, wanted: list[str]) -> list[tuple[int, int, int]]:
    """How many words there are in each segment, or in two neighbours that only have them together: count, first, last."""
    marks: dict[int, int] = {}
    for bit, word in enumerate(wanted):
        at = told.plain.find(f" {word}")
        while at >= 0:
            line = bisect_right(told.lines, at) - 1
            marks[line] = marks.get(line, 0) | 1 << bit
            at = told.plain.find(f" {word}", told.lines[line + 1]) if line + 1 < len(told.lines) else -1
    out = []
    for line in sorted(marks):
        own, following = marks[line], marks.get(line + 1, 0)
        out.append((own.bit_count(), line, line))
        if own | following not in (own, following) and told.times[2 * line + 2] - told.times[2 * line + 1] <= NEAR:
            out.append(((own | following).bit_count(), line, line + 1))
    return out


def search(db: sqlite3.Connection, provider: Provider, text: str, only: set[int] | None = None, limit: int = 40,
           index: Index | None = None, taken: Callable[[int], str | None] | None = None) -> dict:
    """Moments in which someone says all of the words. If there are none, those with most of them."""
    wanted, most, hits = find.words(text), 1, []
    if not wanted:
        return {"moments": [], "partial": False}
    for content_id, told in (index or Index()).refresh(db, stage(provider)).items():
        if only is None or content_id in only:
            matches = _matches(told, wanted)
            most = max(most, max((m[0] for m in matches), default=0))
            matches = [m for m in matches if m[0] == most]
            if matches:
                hits.append((content_id, told, matches))
    if taken is None:
        dates = {i["content_id"]: i["taken"] and i["taken"].isoformat() for i in library.build(db)}
        taken = dates.get
    hits = [h for h in hits if h[2][0][0] == most]
    hits.sort(key=lambda h: h[0])
    hits.sort(key=lambda h: taken(h[0]) or "", reverse=True)
    moments = []
    for content_id, told, matches in hits:
        used = -1
        for _, first, last in matches:
            if first <= used:
                continue  # Its first segment is already shown with the one before it.
            used = last
            start = told.times[2 * first]
            moments.append({"content_id": content_id, "start": start, "end": told.times[2 * last + 1], "best": start,
                            "text": " ".join(told.texts[first:last + 1])})
        if len(moments) >= limit:
            break
    return {"moments": moments[:limit], "partial": bool(moments) and most < len(wanted)}
