"""Use an installed Iksha like a new person: python tools/check_install.py IKSHA_PROGRAM FFMPEG

It makes three short videos, adds their folder on the page, lets the model see them, and searches.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

COLOURS = {"red": "a red screen", "green": "a green screen", "blue": "a blue screen"}


def main(iksha: str, ffmpeg: str) -> None:
    with tempfile.TemporaryDirectory(prefix="iksha-install-", ignore_cleanup_errors=True) as temp:
        videos = Path(temp).resolve() / "Été videos"
        videos.mkdir()
        for colour in COLOURS:
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"color=c={colour}:s=640x360:d=8",
                            "-pix_fmt", "yuv420p", str(videos / f"{colour}.mp4")], check=True)
        before = {file.name: file.read_bytes() for file in videos.iterdir()}
        # The icon also makes an empty catalogue if there is none.
        subprocess.run([iksha, "shortcut", "--new", "--folder", temp], check=True)
        process = subprocess.Popen([iksha, "review"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   env={**os.environ, "PYTHONUNBUFFERED": "1"})
        timer = threading.Timer(400, process.kill)
        timer.start()
        try:
            address = next(found[0].decode() for line in process.stdout if (found := re.search(rb"http://127\S+", line)))
            base = address.split("/?")[0]
            browser = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                  urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            browser.open(address).read()

            def get(route: str) -> dict:
                return json.load(browser.open(base + route, timeout=120))

            def post(route: str, data: dict) -> None:
                browser.open(urllib.request.Request(base + route, json.dumps(data).encode(),
                                                    {"Content-Type": "application/json", "Origin": base}), timeout=120).read()

            def wait(done) -> None:
                while not done():
                    time.sleep(0.5)

            post("/api/folder/add", {"path": str(videos)})
            wait(lambda: (get("/api/overview").get("last_scan") or {}).get("status") == "complete")
            assert get("/api/overview")["inventory"]["files"] == 3
            print("== Three videos were listed", flush=True)
            post("/api/job/start", {"kind": "see", "dir_id": get("/api/see/places")["places"][0]["dir_id"]})
            wait(lambda: get("/api/job")["job"]["state"] != "running")
            job = get("/api/job")["job"]
            assert job["state"] == "done" and job["result"]["new"] == 3 and not job["result"]["problems"], job
            for colour, words in COLOURS.items():
                first = get("/api/find/pictures?" + urllib.parse.urlencode({"q": words, "kind": "video"}))["moments"][0]
                assert first["file"]["path"].endswith(f"{colour}.mp4"), (words, first["file"]["path"])
                preview = browser.open(f"{base}/media/preview?id={first['file']['content_id']}&at={first['best']:.3f}", timeout=60)
                assert preview.read(2) == b"\xff\xd8"
            assert get("/api/find/pictures")["processor"]  # GitHub's machines have no graphics card for this.
            print("== Every search found the right video first", flush=True)
        finally:
            timer.cancel()
            process.kill()
            process.wait(30)
        assert {file.name: file.read_bytes() for file in videos.iterdir()} == before
    print("The installed Iksha works")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    sys.stdout.reconfigure(errors="backslashreplace")
    main(sys.argv[1], sys.argv[2])
