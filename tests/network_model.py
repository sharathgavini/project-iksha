"""A fake local model that tries to reach the internet and answers only if that is impossible."""

import json
import socket
import sys

request = json.loads(sys.stdin.readline())
try:
    socket.create_connection(("192.0.2.1", 80), timeout=3)
except OSError as error:
    if error.errno == 101:
        print(json.dumps({"tags": [{"rain": 0.5} for _ in request["frames"]]}))
        raise SystemExit
raise SystemExit("the network was reachable")
