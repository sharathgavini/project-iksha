"""Suggest clips of 30 to 60 seconds from one video or from all videos of an event, for example for social media.

It uses only what is stored already: what a picture model saw about every four seconds and, if it was measured, light,
movement and sound. So it takes a moment and reads no video. Every second of the video is either in a suggestion or in
the rest with a reason, so that nothing is left out silently. It changes nothing.
"""

from __future__ import annotations

import json
import math
import sqlite3
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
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
    "alike": "looks like a suggestion above", "weaker": "stands out less than the suggestions", "short": "the whole video is shorter than 30 seconds", 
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


@dataclass(frozen=True, slots=True)
class Video:
    """What is stored about one video: when each picture was taken, its numbers, and the measurements if there are any."""
    at: list[float]
    rows: list[list[float]]
    length: float
    look: dict | None


def suggest(db: sqlite3.Connection, provider: Provider, numbers: list[int], about: str = "", memory: dict | None = None,
            most: int = MOST) -> dict:
    """The best parts of one or more videos, best first, and everything else. Each part names its video."""
    step, known, unseen = stage(provider), [], []
    for number in numbers:
        if seen := _stored(db, number, step):
            flat, wide = _unpack(seen["vectors"]), seen["dimensions"]
            rows = [_unit(flat[i:i + wide].tolist()) for i in range(0, len(flat), wide)]
            known.append((number, Video(seen["at"], rows, seen["duration"], _stored(db, number, LOOK))))
        else:
            unseen.append(number)
    if not known:
        return {"suggestions": [], "rest": [], "measured": False, "duration": 0.0, "unseen": unseen}
    words = _words(provider, (*SCENES, *DULL, *([about] if about else [])), {} if memory is None else memory)
    split = len(SCENES) + len(DULL)
    found = plan([v for _, v in known], words[:len(SCENES)], words[len(SCENES):split], words[split] if about else None, most)
    for part in (*found["suggestions"], *found["rest"]):
        part["content_id"] = known[part.pop("video")][0]
    return {**found, "unseen": unseen}


def plan(videos: list[Video], scenes: list, dull: list, about: list | None = None, most: int = MOST) -> dict:
    """All videos are measured together, as if they were one. So their parts can be compared, but no part crosses a border."""
    first, last, at, owner = [], [], [], []
    for n, video in enumerate(videos):
        # A picture stands for the time around it, up to halfway to the next one. Nothing is claimed about a long gap.
        gap = video.length / len(video.at)
        reach = max(LONGEST_GAP / 2, 0.75 * gap if gap > 2 * EVERY and len(video.at) >= 1000 else 0)
        middle = [(a + b) / 2 for a, b in zip(video.at, video.at[1:])]
        first += [max(0.0, t - reach, m) for t, m in zip(video.at, [0.0, *middle], strict=True)]
        last += [min(video.length, t + reach, m) for t, m in zip(video.at, [*middle, video.length], strict=True)]
        at += video.at
        owner += [n] * len(video.at)
    rows, count = [row for v in videos for row in v.rows], len(at)
    joined = [i > 0 and owner[i] == owner[i - 1] and first[i] - last[i - 1] < 0.01 for i in range(count)]

    def against(word: list[float]) -> list[float]:
        return [math.sumprod(row, word) for row in rows]

    def flat(values: list[float]) -> list[float]:
        mean = sum(values) / count
        return [v - mean for v in values]

    fits = [flat(against(w)) for w in scenes]  # Each text has a level of its own, so only the difference in these videos counts.
    boring = [flat(against(w)) for w in dull]
    appeal = _even([max(f[i] for f in fits) - max(b[i] for b in boring) for i in range(count)])
    average = [sum(column) / count for column in zip(*rows, strict=True)]
    own = [_unit([v - a for v, a in zip(row, average, strict=True)]) for row in rows]  # What sets a picture apart from the others.
    rare = _even([1 - math.sumprod(row, average) for row in rows])
    # How much the picture changed since the one before.
    change = _even([1 - math.sumprod(rows[i - 1], rows[i]) if joined[i] else 0.0 for i in range(count)])
    wanted = _even(against(about)) if about else [0.0] * count
    loud, moving, trouble = _measured(videos, owner, at, first, last)
    value = [appeal[i] + 0.5 * rare[i] + 0.4 * loud[i] + 0.3 * moving[i] + 0.3 * change[i] + 2 * wanted[i] - (1.5 if trouble[i] == "still" else 0)
             for i in range(count)]

    border = [max(0.0, change[i]) / 3 if joined[i] else 1.0 for i in range(count)] + [1.0]  # A new scene is a good place to cut.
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
                score = (sums[j + 1] - sums[i]) / (j + 1 - i) + 0.35 * max(value[i:j + 1]) + 0.4 * (border[i] + border[j + 1])
                windows.append((score, i, j))

    length = sum(v.length for v in videos)
    chosen: list[tuple[int, int]] = []
    near = [-1.0] * count  # How much each picture looks like something that was suggested already.
    for _ in range(min(most, max(1, round(length / PER_CLIP)))):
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
        def mean(values: list[float], i: int = i, j: int = j) -> float:
            return sum(values[i:j + 1]) / (j + 1 - i)

        common = max(range(len(fits)), key=lambda k: mean(fits[k]))
        why = [text for text, true in (
            ("fits your words", about and mean(wanted) > 0.4), (f"may show {list(SCENES.values())[common]}", mean(fits[common]) > 0),
            ("different from the rest", mean(rare) > 0.4), ("a lot of movement", mean(moving) > 0.4),
            ("livelier sound", mean(loud) > 0.4), ("the picture changes often", mean(change) > 0.4)) if true]
        out.append({"video": owner[i], "start": first[i], "end": last[j], "best": at[max(range(i, j + 1), key=value.__getitem__)],
                    "why": why[:3] or ["clear picture"]})

    rest, begin = [], 0
    for n, video in enumerate(videos):
        end = begin + len(video.at)
        mine = [item for item in out if item["video"] == n]
        if mine and video.look and video.look.get("sound"):
            _quiet(mine, video.look["sound"]["levels"], video.look["sound"]["seconds"], _runs(first[begin:end], last[begin:end], joined[begin:end]))
        for item in mine:
            item["start"], item["end"] = round(item["start"], 3), math.floor(item["end"] * 1000) / 1000
        rest += [{"video": n, **part} for part in _rest(mine, first[begin:end], last[begin:end], trouble[begin:end], near[begin:end], video.length)]
        begin = end
    return {"duration": length, "suggestions": out, "rest": rest, "measured": all(v.look for v in videos)}


def _measured(videos: list[Video], owner: list[int], at, first, last) -> tuple[list[float], list[float], list[str | None]]:
    """Sound and movement of each picture, and what is wrong with it. A video without measurements counts as average."""
    loud, moving, trouble = {}, {}, [None] * len(at)
    ready = {n: ([t / 1000 for t in v.look["at"]], findings(v.look)) for n, v in enumerate(videos) if v.look}
    for i, n in enumerate(owner):
        if n not in ready:
            continue
        look, (times, found) = videos[n].look, ready[n]
        part = look["change"][bisect_left(times, first[i]):bisect_left(times, last[i])]
        moving[i] = sum(part) / len(part) if part else 0.0
        if look.get("sound"):
            second = look["sound"]["seconds"]
            loud[i] = max(look["sound"]["levels"][int(first[i] / second):int(last[i] / second) + 1] or [-90])
        trouble[i] = next((f["reason"] for f in found if f["start"] <= at[i] <= f["end"]), None)

    def fill(known: dict[int, float]) -> list[float]:
        even = dict(zip(known, _even(list(known.values())), strict=True)) if known else {}
        return [even.get(i, 0.0) for i in range(len(at))]

    return fill(loud), fill(moving), trouble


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


def _rest(out: list[dict], first, last, trouble, near, length: float) -> list[dict]:
    """Everything outside the suggestions, in order, each part with the reason."""
    if length < SHORTEST:
        return [{"start": 0.0, "end": length, "reason": "short", "text": REST["short"]}]
    marks = sorted({0.0, length, *first, *last, *(o[k] for o in out for k in ("start", "end"))})
    rest: list[dict] = []
    for a, b in zip(marks, marks[1:]):
        middle = (a + b) / 2
        if any(o["start"] <= middle < o["end"] for o in out):
            continue
        i = bisect_right(first, middle) - 1
        reason = "unseen" if i < 0 or middle >= last[i] else trouble[i] or ("alike" if near[i] >= ALIKE else "weaker")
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
