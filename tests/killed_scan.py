"""Helper process: scan a folder and die without cleanup after a number of listed entries."""

import os
import sys

from iksha.db import open_catalogue
from iksha.enumerate import LocalFiles
from iksha.scanner import Scanner, Scope


class Killer(LocalFiles):
    left = int(sys.argv[3])

    def entries(self, path):
        for entry in super().entries(path):
            Killer.left -= 1
            if Killer.left < 0:
                os.kill(os.getpid(), 9)  # Ends the process at once on Windows too.
            yield entry


import iksha.scanner  # noqa: E402

iksha.scanner.BATCH = 1  # Commit every entry, so that a folder can be left half stored.
db = open_catalogue(sys.argv[1], create=True)
scanner = Scanner(db, Killer())
scanner.run(scanner.start([Scope(sys.argv[2])]))
