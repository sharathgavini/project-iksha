"""Suggest clips of 30 to 60 seconds from a longer video, for example for social media.

It uses only what is stored already: what a picture model saw about every four seconds and, if it was measured, light,
movement and sound. So it takes a moment and reads no video. Every second of the video is either in a suggestion or in
the rest with a reason, so that nothing is left out silently. It changes nothing.
"""

from __future__ import annotations

import json
import math
import sqlite3
from bisect import bisect_left
from itertools import accumulate

from .footage import LOOK
from .moments import EVERY, _unpack, stage
from .providers import PictureRequest, Provider, ask
from .stages import canonical
from .suggest import LONGEST_GAP, findings

SHORTEST, LONGEST = 30.0, 60.0
PER_CLIP, MOST = 150, 12  # One suggestion for this many seconds of video, and never more than this.
ALIKE = 0.5  # From here on, two parts of a video count as the same kind of scene.
# What often works in a short video, in words for the model, and the words that are shown. First guesses.
SCENES = {
    "an exciting moment with people in fast action": "action",
    "a beautiful wide landscape with a dramatic sky": "a landscape",
    "friends laughing and smiling together": "people having fun",
    "a close-up of the face of a person": "a face",
    "a group of people moving together": "a group",
    "golden sunlight at sunset or sunrise": "golden light",
    "a crowd cheering and celebrating": "a celebration",
    "rain, snow or splashing water": "water or weather",
    "an animal looking at the camera": "an animal",
    "a close-up of hands doing something with skill": "a detail",
}
DULL = ("the ground filmed by accident", "a blurry picture without a clear subject", "an empty plain wall",
        "a finger covering the lens")
REST = {
    "unseen": "Iksha has no picture of this part", "dark": "almost black", "covered": "the lens may be covered",
    "blurred": "blurry", "still": "nothing moves", "partly": "only part of the picture could be read",
    "alike": "looks like a suggestion above", "weaker": "stands out less than the suggestions", 
}


def _even(values: list[float]) -> list[float]:
    """Measured from the average of this video, in units of its usual spread. So different measures can be added."""
    mean = sum(values) / len(values)
    spread = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
    return [max(-3.0, min(3.0, (v - mean) / spread)) if spread > 1e-6 else 0.0 for v in values]


def _unit(row: list[float]) -> list[float]:
    length = math.hypot(*row)
    return [v / length for v in row] if length > 1e-6 else [0.0] * len(row)


def _words(provider: Provider, texts: tuple[str, ...], memory: dict) -> list[list[float]]:
    key = (provider.info.name, provider.info.revision, canonical(provider.info.identity))
    if missing := [t for t in texts if (key, t) not in memory]:
        for text, row in zip(missing, ask(provider, PictureRequest((), tuple(missing)))["vectors"], strict=True):
            memory[key, text] = _unit(row)
    return [memory[key, t] for t in texts]


def _stored(db: sqlite3.Connection, content_id: int, step) -> dict | None:
    row = db.execute("SELECT output FROM stage_results WHERE content_id=? AND stage=? AND version=? AND settings=? AND state='done' "
                     "ORDER BY finished_at DESC LIMIT 1", (content_id, step.name, step.version, canonical(step.settings))).fetchone()
    return row and json.loads(row[0])


def suggest(db: sqlite3.Connection, provider: Provider, content_id: int, about: str = "", memory: dict | None = None) -> dict | None:
    """Suggestions, best first, and the rest of the video. None if the model has not seen this video."""
    seen = _stored(db, content_id, stage(provider))
    if seen is None:
        return None
    wide = seen["dimensions"]
    numbers = _unpack(seen["vectors"])
    rows = [_unit(numbers[i:i + wide].tolist()) for i in range(0, len(numbers), wide)]
    memory = {} if memory is None else memory
    words = _words(provider, (*SCENES, *DULL, *([about] if about else [])), memory)
    return plan(seen["at"], rows, seen["duration"], words[:len(SCENES)], words[len(SCENES):len(SCENES) + len(DULL)],
                words[len(SCENES) + len(DULL)] if about else None, _stored(db, content_id, LOOK))


def plan(at: list[float], rows: list[list[float]], length: float, scenes: list, dull: list, about: list | None, look: dict | None) -> dict:
    count = len(at)
    # A picture stands for the time around it, up to halfway to the next one. Nothing is claimed about a long gap.
    reach = max(LONGEST_GAP / 2, 0.75 * length / count if length / count > EVERY * 2 and count >= 1000 else 0)
    middle = [(a + b) / 2 for a, b in zip(at, at[1:])]
    first = [max(0.0, t - reach, m) for t, m in zip(at, [0.0, *middle], strict=True)]
    last = [min(length, t + reach, m) for t, m in zip(at, [*middle, length], strict=True)]

    against = lambda word: [math.sumprod(row, word) for row in rows]  # noqa: E731

    def flat(values: list[float]) -> list[float]:
        mean = sum(values) / count
        return [v - mean for v in values]

    fits = [flat(against(w)) for w in scenes]  # Each text has a level of its own, so only the difference in this video counts.
    boring = [flat(against(w)) for w in dull]
    best_scene = [max(range(len(fits)), key=lambda k: fits[k][i]) for i in range(count)]
    appeal = _even([max(f[i] for f in fits) - max(b[i] for b in boring) for i in range(count)])
    average = [sum(column) / count for column in zip(*rows, strict=True)]
    own = [_unit([v - a for v, a in zip(row, average, strict=True)]) for row in rows]  # What sets a picture apart from the others.
    rare = _even([1 - math.sumprod(row, average) for row in rows])
    steps = [1 - math.sumprod(a, b) for a, b in zip(rows, rows[1:])]  # How much the picture changes up to the next one.
    change = _even([0.0, *steps]) if steps else [0.0]
    wanted = _even(against(about)) if about else [0.0] * count
    loud, moving, trouble = [0.0] * count, [0.0] * count, [None] * count
    levels = look["sound"]["levels"] if look and look.get("sound") else None
    if look:
        times = [t / 1000 for t in look["at"]]
        moved = []
        for a, b in zip(first, last, strict=True):
            part = look["change"][bisect_left(times, a):bisect_left(times, b)]
            moved.append(sum(part) / len(part) if part else 0.0)
        moving = _even(moved)
        if levels:
            second = look["sound"]["seconds"]
            loud = _even([max(levels[int(a / second):int(b / second) + 1] or [-90]) for a, b in zip(first, last, strict=True)])
        for found in findings(look):
            for i, t in enumerate(at):
                if found["start"] <= t <= found["end"]:
                    trouble[i] = trouble[i] or found["reason"]
    value = [appeal[i] + 0.5 * rare[i] + 0.4 * loud[i] + 0.3 * moving[i] + 0.3 * change[i] + 2 * wanted[i] - (1.5 if trouble[i] == "still" else 0)
             for i in range(count)]

    joined = [i > 0 and first[i] - last[i - 1] < 0.01 for i in range(count)]
    border = [1.0 if i == 0 or not joined[i] else max(0.0, change[i]) / 3 for i in range(count)]  # A new scene is a good place to cut.
    sums, bad = [0.0, *accumulate(value)], [0, *accumulate(t not in (None, "still") for t in trouble)]
    windows = []
    for i in range(count):
        for j in range(i, count):
            if j > i and not joined[j]:
                break
            span = last[j] - first[i]
            if span > LONGEST:
                break
            if span >= SHORTEST and bad[j + 1] - bad[i] <= (j + 1 - i) / 10:
                score = (sums[j + 1] - sums[i]) / (j + 1 - i) + 0.35 * max(value[i:j + 1]) \
                    + 0.4 * (border[i] + (border[j + 1] if j + 1 < count else 1.0))
                windows.append((score, i, j))

    chosen: list[tuple[int, int]] = []
    near = [-1.0] * count  # How much each picture looks like something that was suggested already.
    for _ in range(min(MOST, max(1, round(length / PER_CLIP)))):
        alike = [0.0, *accumulate(max(0.0, v) for v in near)]
        free = [(score - 1.5 * (alike[j + 1] - alike[i]) / (j + 1 - i), -i, -j) for score, i, j in windows
                if all(j < a or i > b for a, b in chosen)]
        if not free:
            break
        _, i, j = max(free)
        i, j = -i, -j
        chosen.append((i, j))
        centre = _unit([sum(column) for column in zip(*own[i:j + 1], strict=True)])
        near = [max(old, math.sumprod(row, centre)) for old, row in zip(near, own, strict=True)]

    out = []
    for i, j in chosen:
        size = j + 1 - i
        mean = lambda values: sum(values[i:j + 1]) / size  # noqa: E731, B023
        peak = max(range(i, j + 1), key=value.__getitem__)
        common = max(range(len(fits)), key=lambda k: mean(fits[k]))
        why = [text for text, true in (
            ("fits your words", about and mean(wanted) > 0.4), (f"may show {list(SCENES.values())[common]}", mean(fits[common]) > 0),
            ("different from the rest of the video", mean(rare) > 0.4), ("a lot of movement", mean(moving) > 0.4),
            ("livelier sound", mean(loud) > 0.4), ("the picture changes often", mean(change) > 0.4)) if true]
        out.append({"start": first[i], "end": last[j], "best": at[peak], "why": why[:3] or ["clear picture"]})
    if levels:
        _quiet(out, levels, look["sound"]["seconds"], [(a, b) for a, b in _runs(first, last, joined)])
    for item in out:
        item["start"], item["end"] = round(item["start"], 3), math.floor(item["end"] * 1000) / 1000
    return {"duration": length, "suggestions": out, "rest": _rest(out, at, first, last, trouble, near, length), "measured": look is not None}


def _runs(first: list[float], last: list[float], joined: list[bool]) -> list[tuple[float, float]]:
    starts = [i for i, j in enumerate(joined) if not j]
    return [(first[a], last[b - 1]) for a, b in zip(starts, [*starts[1:], len(joined)], strict=True)]


def _quiet(out: list[dict], levels: list[int], second: float, runs: list[tuple[float, float]]) -> None:
    """Move each end to a clearly quieter place up to two seconds away, so that a word is less often cut in half."""
    for item in out:
        low, high = next((a, b) for a, b in runs if a <= item["start"] < b)
        low = max([low, *(o["end"] for o in out if o["end"] <= item["start"])])
        high = min([high, *(o["start"] for o in out if o["start"] >= item["end"])])
        for side in ("start", "end"):
            now, other = item[side], item["end" if side == "start" else "start"]
            here = levels[min(int(now / second), len(levels) - 1)]
            places = [((n + 0.5) * second, level) for n, level in enumerate(levels) if abs((n + 0.5) * second - now) <= 2]
            places = [(level, abs(t - now), t) for t, level in places if low <= t <= high and SHORTEST <= abs(other - t) <= LONGEST]
            if places and min(places)[0] <= here - 6:
                item[side] = min(places)[2]


def _rest(out: list[dict], at, first, last, trouble, near, length: float) -> list[dict]:
    """Everything outside the suggestions, in order, each part with the reason."""
    marks = sorted({0.0, length, *first, *last, *(o[k] for o in out for k in ("start", "end"))})
    rest: list[dict] = []
    for a, b in zip(marks, marks[1:]):
        middle = (a + b) / 2
        if any(o["start"] <= middle < o["end"] for o in out):
            continue
        i = next((i for i in range(len(at)) if first[i] <= middle < last[i]), None)
        reason = "unseen" if i is None else trouble[i] or ("alike" if near[i] >= ALIKE else "weaker")
        if rest and rest[-1]["end"] == a and rest[-1]["reason"] == reason:
            rest[-1]["end"] = b
        else:
            rest.append({"start": a, "end": b, "reason": reason})
    # Many tiny parts would hide the long ones. A part below five seconds joins the one before it.
    joined: list[dict] = []
    for part in rest:
        if joined and joined[-1]["end"] == part["start"] and min(part["end"] - part["start"], joined[-1]["end"] - joined[-1]["start"]) < 5:
            if part["end"] - part["start"] > joined[-1]["end"] - joined[-1]["start"]:
                joined[-1]["reason"] = part["reason"]
            joined[-1]["end"] = part["end"]
        elif joined and joined[-1]["end"] == part["start"] and joined[-1]["reason"] == part["reason"]:
            joined[-1]["end"] = part["end"]
        else:
            joined.append(part)
    return [{**p, "text": REST[p["reason"]]} for p in joined]
