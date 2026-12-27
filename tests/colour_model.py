"""A tiny stand-in for a picture model. It really compares pictures and words, but it knows only three colours."""

import base64
import json
import subprocess
import sys

COLOURS = ("red", "green", "blue")
for line in sys.stdin:
    request = json.loads(line)
    out = []
    for frame in request["frames"]:
        pixel = subprocess.run(["ffmpeg", "-v", "error", "-f", "mjpeg", "-i", "pipe:0", "-vf", "scale=1:1", "-f", "rawvideo",
                                "-pix_fmt", "rgb24", "pipe:1"], input=base64.b64decode(frame), stdout=subprocess.PIPE, check=True).stdout
        out.append([value + 1 for value in pixel[:3]])
    out += [[float(colour in text.lower()) + 0.01 for colour in COLOURS] for text in request["texts"]]
    print(json.dumps({"vectors": out}), flush=True)
