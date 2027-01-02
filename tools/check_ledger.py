"""Validate .iksha/tasks.json against the backlog table in requirements.md."""

from __future__ import annotations

import json
import re
import sys
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
EXPECTED_TICKETS = 45
REQUIRED = {
    "id", "parent", "title", "objective", "role", "depends_on", "acceptance",
    "size", "verification_environment", "status", "owner_acceptance", "blockers", "evidence",
}


def backlog(text: str) -> dict[str, tuple[str, list[str], str]]:
    """Map ticket ID to (title, dependencies, closing evidence)."""
    found = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 5 and re.fullmatch(r"[A-Z]+-?\d+", cells[0]):
            ticket, _, title, deps, evidence = cells
            if ticket in found:
                raise ValueError(f"duplicate backlog ID {ticket}")
            found[ticket] = (title, [] if deps == "—" else re.split(r",\s*", deps), evidence)
    return found


def problems(ledger: dict, requirements: str) -> list[str]:
    out: list[str] = []
    tickets = backlog(requirements)
    tasks = {task["id"]: task for task in ledger["tasks"]}
    if len(tickets) != EXPECTED_TICKETS:
        out.append(f"requirements list {len(tickets)} tickets, expected {EXPECTED_TICKETS}")
    if len(tasks) != len(ledger["tasks"]):
        out.append("task IDs are not unique")
    originals = {key for key, task in tasks.items() if task.get("parent") is None}
    for ticket in sorted(set(tickets) ^ originals):
        out.append(f"{ticket}: present in only one of requirements and ledger")

    statuses = set(ledger["conventions"]["statuses"])
    for key, task in tasks.items():
        if missing := REQUIRED - task.keys():
            out.append(f"{key}: missing {sorted(missing)}")
            continue
        if key in tickets:
            title, deps, evidence = tickets[key]
            if (task["title"], task["depends_on"]) != (title, deps) or evidence not in task["acceptance"]:
                out.append(f"{key}: differs from requirements")
        if task["parent"] is not None and task["parent"] not in originals:
            out.append(f"{key}: unknown parent {task['parent']}")
        if task["status"] not in statuses:
            out.append(f"{key}: unknown status {task['status']}")
        if unknown := set(task["depends_on"]) - tasks.keys():
            out.append(f"{key}: unknown dependencies {sorted(unknown)}")
        if task["status"] == "done":
            if not task["evidence"]:
                out.append(f"{key}: done without evidence")
            if unfinished := [d for d in task["depends_on"] if d in tasks and tasks[d]["status"] != "done"]:
                out.append(f"{key}: done before {unfinished}")
            if task["parent"] is None and task["owner_acceptance"] == "pending":
                out.append(f"{key}: done without owner acceptance")
        if task["status"] in {"review", "needs-local-validation"} and not task["evidence"]:
            out.append(f"{key}: {task['status']} without evidence")
    try:
        graph = {key: set(task["depends_on"]) for key, task in tasks.items()}
        for key, task in tasks.items():
            if task["parent"] in graph:
                graph[task["parent"]].add(key)
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        out.append(f"dependency cycle: {error.args[1]}")
    return out


def main() -> int:
    ledger = json.loads((REPO / ".iksha/tasks.json").read_text(encoding="utf-8"))
    checkpoint = json.loads((REPO / ".iksha/checkpoint.json").read_text(encoding="utf-8"))
    found = problems(ledger, (REPO / "requirements.md").read_text(encoding="utf-8"))
    known = {task["id"] for task in ledger["tasks"]}
    if unknown := set(checkpoint["task_ids"]) - known:
        found.append(f"checkpoint names unknown tasks {sorted(unknown)}")
    for problem in found:
        print(problem, file=sys.stderr)
    if not found:
        print(f"ledger ok: {EXPECTED_TICKETS} tickets, {len(known) - EXPECTED_TICKETS} subtasks")
    return bool(found)


if __name__ == "__main__":
    raise SystemExit(main())
