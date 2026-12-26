"""Progress lines with an estimate, and an optional time limit, for work that can take hours."""

from __future__ import annotations

import sys
import time

EVERY = 10  # Seconds between lines.


def span(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"about {minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"about {minutes} min" if minutes else "less than a minute"


def amount(count: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1000:
            return f"{count:.0f} {unit}"
        count /= 1000
    return f"{count:.2f} TB"


class Progress:
    """Prints no file names, so that the output can be shared."""

    def __init__(self, minutes: float | None = None, out=None, now=time.monotonic):
        self.now, self.out = now, out
        self.deadline = None if minutes is None else now() + minutes * 60
        self.stopped = False
        self.start("", 0, 0)

    def start(self, title: str, files: int, size: int) -> None:
        self.title, self.files, self.size = title, files, size
        self.done = self.read = 0
        self.began = self.last = self.now()

    def add(self, size: int = 0, files: int = 0) -> None:
        self.read += size
        self.done += files
        now = self.now()
        if self.out is None or now - self.last < EVERY:
            return
        self.last, passed = now, now - self.began
        share = self.read / self.size if self.size else self.done / max(self.files, 1)
        line = f"{self.title}: {self.done:,} of {self.files:,} files"
        if self.size:
            line += f", {amount(self.read)} of {amount(self.size)}, {amount(self.read / passed)}/s"
        if 0 < share <= 1:
            line += f", {span(passed / share - passed)} left"
        print(line, file=self.out, flush=True)

    def expired(self) -> bool:
        """True once the time is used up. Ask between files, so that no finished reading is lost."""
        if self.deadline is not None and self.now() >= self.deadline:
            self.stopped = True
        return self.stopped


def console(minutes: float | None) -> Progress:
    return Progress(minutes, sys.stderr)
