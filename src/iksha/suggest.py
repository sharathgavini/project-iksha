"""Suggest which videos to look at first, with reasons and times. It never says that a video can be deleted.

The measurements are stored and the rules below are applied when the list is shown, so changing a rule
does not read any video again.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import Counter

from . import paths
from .db import transaction
from .footage import LOOK, LOOK_STAGES
from .stages import Stage, canonical

# First guesses, tried on generated videos only. The owner's decisions show whether they fit.
BLACK, PLAIN, UNSHARP, STILL = 32, 12, 3, 4  # Of 255.
QUIET = -50  # Decibels below the loudest possible sound.
LONGEST_GAP = 12  # Seconds between two pictures. Beyond that nothing is claimed about the time between them.
SHORTEST = {"dark": 3, "covered": 3, "blurred": 5, "still": 20}
VERY_SHORT = 3
LIVE_PHOTO = 6  # A clip this short next to a photo of the same name belongs to that photo.
REASONS = {
    "dark": "almost black", "covered": "nothing to see, the lens may be covered", "blurred": "blurry",
    "still": "nothing moves", "short": "very short", "partly": "only part of the picture could be read",
}
DECISIONS = ("keep", "discard", "unsure")
VIEWS = ("open", *DECISIONS)


def _runs(at: list[float], flags: list[bool], length: float, shortest: float) -> list[tuple[float, float]]:
    """Ranges in which every measured moment has the flag. They end at the last such moment, not at the next one."""
    out, first = [], None
    for i, flag in enumerate(flags):
        if first is not None and (not flag or at[i] - at[i - 1] > LONGEST_GAP):
            out.append((at[first], at[i - 1]))
            first = None
        if flag and first is None:
            first = i
    if first is not None:
        out.append((at[first], length if length - at[-1] <= LONGEST_GAP else at[-1]))
    return [(a, min(b, length)) for a, b in out if min(b, length) - a >= shortest]


def findings(look: dict) -> list[dict]:
    """What was noticed, as ranges in seconds from the start."""
    at, length = [t / 1000 for t in look["at"]], look["duration"]
    kind = []
    for bright, contrast, detail in zip(look["brightest"], look["contrast"], look["detail"], strict=True):
        kind.append("dark" if bright <= BLACK else "covered" if contrast <= PLAIN else "blurred" if detail <= UNSHARP else None)
    out = [{"reason": name, "start": a, "end": b} for name in ("dark", "covered", "blurred")
           for a, b in _runs(at, [k == name for k in kind], length, SHORTEST[name])]
    # A change belongs to the time before a moment, so a still range starts one moment earlier.
    still = [c <= STILL and k is None for c, k in zip(look["change"][1:], kind[1:], strict=True)]
    starts, ends = at[:-1], at[1:]
    first = None
    for i, flag in enumerate([*still, False]):
        good = flag and ends[i] - starts[i] <= LONGEST_GAP
        if good and first is None:
            first = i
        if not good and first is not None:
            end = length if i == len(still) and length - ends[-1] <= LONGEST_GAP else ends[i - 1]
            if end - starts[first] >= SHORTEST["still"]:
                out.append({"reason": "still", "start": starts[first], "end": end})
            first = None
    for item in out:
        item["sound"] = _sound(look, item["start"], item["end"])
    if length - at[-1] > max(LONGEST_GAP, length / 10):
        out.append({"reason": "partly", "start": at[-1], "end": length, "sound": _sound(look, at[-1], length)})
    return sorted(out, key=lambda f: f["start"])


def _sound(look: dict, start: float, end: float) -> str:
    """'none', 'quiet', 'heard' or 'unknown'. Two louder moments are allowed, such as pressing the button."""
    if look["sound_state"] != "measured":
        return look["sound_state"]
    step, levels = look["sound"]["seconds"], look["sound"]["levels"]
    part = levels[int(start / step):int(end / step) + 1]
    if len(part) * step < (end - start) * 0.9 - step:
        return "unknown"  # The sound stops before the picture does.
    return "heard" if sum(level > QUIET for level in part) > min(2, len(part) // 3) else "quiet"


def _covered(found: list[dict]) -> float:
    total, last = 0.0, 0.0
    for item in found:
        total += max(0.0, item["end"] - max(item["start"], last))
        last = max(last, item["end"])
    return total


def _judge(look: dict) -> dict:
    length, found = look["duration"], findings(look)
    seen = _covered([f for f in found if f["reason"] != "partly"])
    if length <= VERY_SHORT and not found:
        sound = _sound(look, 0, length)
        found = [{"reason": "short", "start": 0.0, "end": length, "sound": sound}]
        seen = length
    whole = bool(found) and length - seen <= max(2.0, length / 10) and all(f["reason"] != "partly" for f in found)
    silent = all(f["sound"] in ("none", "quiet") for f in found)
    return {"duration": length, "findings": found, "noticed_seconds": round(seen, 3),
            # 1: the whole recording and no sound. 2: the whole recording, but listen first. 3: only parts of it.
            "level": 0 if not found else 1 if whole and silent else 2 if whole else 3}


def build(db: sqlite3.Connection, memory: dict[str, dict] | None = None) -> dict:
    """Every video with its measurements judged by the present rules, most noticeable first.

    ``memory`` keeps the judgement of each measurement between calls, because there can be thousands.
    """
    memory = {} if memory is None else memory
    looks, failed = {}, set()
    for row in db.execute("SELECT result_id, content_id, output_hash, state FROM stage_results WHERE stage=? AND version=? AND settings=? "
                          "ORDER BY finished_at", (LOOK.name, LOOK.version, canonical(LOOK.settings))):
        if row["state"] == "done":
            if row["output_hash"] not in memory:
                output = db.execute("SELECT output FROM stage_results WHERE result_id=?", (row["result_id"],)).fetchone()[0]
                memory[row["output_hash"]] = _judge(json.loads(output))
            looks[row["content_id"]] = memory[row["output_hash"]]
        elif row["state"] == "failed":
            failed.add(row["content_id"])
    # Without its length a video is not looked at.
    failed |= {r[0] for r in db.execute("SELECT content_id FROM stage_results WHERE stage=? AND version=? AND state='failed'",
                                        (LOOK_STAGES[0].name, LOOK_STAGES[0].version))}
    chosen = {r["content_id"]: r["decision"] for r in db.execute("SELECT * FROM review_decisions")}
    items: dict[int, dict] = {}
    seen = set()
    counts = Counter(videos=0, looked=0, failed=0, waiting=0, clear=0)
    for row in db.execute(
        "SELECT l.*, EXISTS(SELECT 1 FROM locations p WHERE p.dir_id=l.dir_id AND p.group_key=l.group_key "
        "AND p.state='present' AND p.kind IN ('photo','raw')) has_photo FROM locations l "
        "WHERE l.state='present' AND l.kind='video' AND l.size>0 ORDER BY l.path"):
        number = row["content_id"]
        if number is not None and number in seen:
            if number in items:
                items[number]["copies"] += 1
            continue
        seen.add(number)
        judged = looks.get(number)
        counts["videos"] += 1
        counts["looked" if judged else "failed" if number in failed else "waiting"] += 1
        if not judged or row["has_photo"] and judged["duration"] <= LIVE_PHOTO:
            continue
        if not judged["level"]:
            counts["clear"] += 1
        items[number] = {"content_id": number, "path": paths.show(row["path"]), "size": row["size"], "copies": 1,
                         "decision": chosen.get(number), **judged}
    ranked = sorted((i for i in items.values() if i["level"] or i["decision"]),
                    key=lambda i: (i["level"] or 9, -i["noticed_seconds"], i["path"]))
    return {"items": ranked, "counts": dict(counts), "judged": _judged(ranked)}


def _judged(items: list[dict]) -> list[dict]:
    """How often the owner agreed, per reason. This shows which rule needs work."""
    out = {reason: Counter() for reason in REASONS}
    for item in items:
        for reason in {f["reason"] for f in item["findings"]} if item["decision"] else ():
            out[reason][item["decision"]] += 1
    return [{"reason": r, "text": REASONS[r], **{d: c[d] for d in DECISIONS}} for r, c in out.items() if c]


def show(built: dict, view: str = "open", limit: int = 50) -> dict:
    wanted = [i for i in built["items"] if (i["level"] and not i["decision"] if view == "open" else i["decision"] == view)]
    return {"counts": built["counts"], "judged": built["judged"], "total": len(wanted), "items": [
        {**i, "findings": [{**f, "text": REASONS[f["reason"]]} for f in i["findings"]]} for i in wanted[:limit]],
        "views": {v: sum((bool(i["level"]) and not i["decision"]) if v == "open" else i["decision"] == v
                         for i in built["items"]) for v in VIEWS}}


def decide(db: sqlite3.Connection, content_id: int, decision: str | None, now=time.time) -> None:
    """Remember what the owner thinks of a recording. Nothing happens to the file."""
    with transaction(db):
        if not db.execute("SELECT 1 FROM contents WHERE content_id=?", (content_id,)).fetchone():
            raise LookupError("no such recording")
        if decision is None:
            db.execute("DELETE FROM review_decisions WHERE content_id=?", (content_id,))
        else:
            db.execute("INSERT OR REPLACE INTO review_decisions VALUES(?,?,?)", (content_id, decision, now()))


def places(db: sqlite3.Connection, stages: list[Stage] = LOOK_STAGES) -> list[dict]:
    """Folders with recordings that the last of these stages has not tried yet, including those in folders inside them."""
    folders = {r["dir_id"]: r for r in db.execute("SELECT dir_id, parent_id, path FROM directories")}
    stage = stages[-1]
    sums: dict[int, list[int]] = {}
    for row in db.execute(
        "SELECT dir_id, count(*) files, sum(size) bytes FROM locations WHERE state='present' AND size>0 "
        f"AND kind IN ({','.join('?' * len(stage.kinds))}) "
        "AND (content_id IS NULL OR content_id NOT IN (SELECT content_id FROM stage_results WHERE stage=? AND version=? "
        "AND settings=? AND state IN ('done','failed') "
        "UNION SELECT content_id FROM stage_results WHERE stage=? AND version=? AND state='failed')) GROUP BY dir_id",
        (*sorted(stage.kinds), stage.name, stage.version, canonical(stage.settings), stages[0].name, stages[0].version)):
        at, seen = row["dir_id"], set()
        while at in folders and at not in seen:
            seen.add(at)
            total = sums.setdefault(at, [0, 0])
            total[0] += row["files"]
            total[1] += row["bytes"]
            at = folders[at]["parent_id"]
    return sorted(({"dir_id": i, "path": paths.show(folders[i]["path"]), "files": files, "bytes": size}
                   for i, (files, size) in sums.items()), key=lambda p: p["path"])
