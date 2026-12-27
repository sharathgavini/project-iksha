"""A stand-in for a speech model. It cannot understand words: it answers "tone" for each stretch of loud sound."""

import base64
import io
import json
import sys
import wave
from array import array

STEP = 800  # 0.05 seconds.
for line in sys.stdin:
    with wave.open(io.BytesIO(base64.b64decode(json.loads(line)["audio"]))) as sound:
        if (sound.getframerate(), sound.getnchannels(), sound.getsampwidth()) != (16000, 1, 2):
            raise SystemExit("the sound does not have the agreed form")
        samples = array("h", sound.readframes(sound.getnframes()))
        if len(samples) != sound.getnframes():
            raise SystemExit("the sound says that it is longer than it is")
    if sys.byteorder == "big":
        samples.byteswap()
    segments, start = [], None
    for at in range(0, len(samples) + STEP, STEP):
        loud = max(map(abs, samples[at:at + STEP]), default=0) > 1000
        if loud and start is None:
            start = at
        elif not loud and start is not None:
            segments.append({"start": start / 16000, "end": min(at, len(samples)) / 16000, "text": "tone"})
            start = None
    print(json.dumps({"segments": segments}), flush=True)
