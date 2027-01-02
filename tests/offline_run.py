"""Helper process: use Iksha where the system allows no network except loopback, and record connections."""

import contextlib
import fcntl
import http.client
import io
import json
import socket
import struct
import sys
import threading
from pathlib import Path

contacted = []
sys.addaudithook(lambda event, args: contacted.append(args[-1]) if event in ("socket.connect", "socket.getaddrinfo") else None)

with socket.socket() as control:  # Loopback is down in a new network namespace.
    fcntl.ioctl(control, 0x8914, struct.pack("16sh14x", b"lo", 0x1 | 0x40))
try:
    socket.create_connection(("192.0.2.1", 80), timeout=3)
    blocked = False
except OSError as error:
    blocked = error.errno == 101  # Network is unreachable.
contacted.clear()

from iksha import web  # noqa: E402
from iksha.cli import main  # noqa: E402

root, state, weights = sys.argv[1:]


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(["--state", state, *args])
    return {"code": code, "out": out.getvalue(), "err": err.getvalue()}


result = {"blocked": blocked, "scan": run("scan", root), "verify": run("verify"),
          "analyze": run("analyze", "--json"), "tags": run("analyze", "--json", "--tag", "rain")}
Path(weights).unlink()
result["missing_weights"] = run("analyze", "--tag", "rain")
result["duplicates"] = run("duplicates", "--json")
result["contacted_by_commands"] = [repr(c) for c in contacted]

server = web.serve(state)
threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()


def get(path):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=20)
    connection.request("GET", path, headers={"Cookie": f"{server.cookie}={server.token}"})
    response = connection.getresponse()
    return response.status, response.read()


items = json.loads(get("/api/recordings")[1])["items"]
item = next(i for i in items if i["metadata"])
result["preview"] = get(f"/media/preview?id={item['content_id']}")[0]
result["play"] = get(f"/media/play?id={item['location_id']}")[0]
result["contacted_hosts"] = sorted({c[0] if isinstance(c, tuple) else str(c) for c in contacted if c})
server.shutdown()
server.close()
print(json.dumps(result))
