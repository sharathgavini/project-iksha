"""Write down what people say in a recording, with a model that turns sound into timed words."""

from __future__ import annotations

import errno
import io
import math
import wave

from .enumerate import LocalFiles
from .media import VIDEO_DETAILS, media_input, tool_output
from .providers import Provider, TranscriptRequest, ask
from .stages import Stage, StageError, StageInput

PIECE, OVERLAP = 300.0, 5.0  # Seconds. A piece is read with some more on both sides, so that no word is cut in two.
RATE, MAX_SOUND = 16000, 10_000_000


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
