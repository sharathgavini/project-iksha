"""Does a model work on this computer? Free sample pictures with known content, on the graphics card and the processor.

uv run --project tools/picture_model --group check python tools/picture_model/check.py WEIGHTS_FOLDER
"""

import base64
import io
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image
from skimage import data

from picture_model import Model

KNOWN = {"astronaut": "an astronaut", "chelsea": "a cat", "coffee": "a cup of coffee", "rocket": "a rocket on a launch pad",
         "coins": "coins", "horse": "a horse", "moon": "the surface of the moon", "page": "a page of printed text"}


def jpeg(name: str) -> str:
    values = np.asarray(getattr(data, name)())
    out = io.BytesIO()
    Image.fromarray(values.astype("uint8") * 255 if values.dtype == bool else values).convert("RGB").save(out, "JPEG", quality=90)
    return base64.b64encode(out.getvalue()).decode()


frames, right, seen = [jpeg(name) for name in KNOWN], np.arange(len(KNOWN)), []
for gpu in (True, False):
    model = Model(Path(sys.argv[1]), gpu)
    rows = np.array(model.answer({"frames": frames, "texts": list(KNOWN.values())})["vectors"])
    rows /= np.linalg.norm(rows, axis=1, keepdims=True)
    seen.append(rows)
    found = (rows[len(frames):] @ rows[:len(frames)].T).argmax(1) == right
    began = time.perf_counter()
    for _ in range(5):
        model.answer({"frames": frames * 2, "texts": []})
    speed = 5 * 2 * len(frames) / (time.perf_counter() - began)
    print(f"{model.runs['vision'].get_providers()[0]}: {found.sum()} of {len(found)} found, {speed:.0f} pictures per second")
    if not found.all():
        sys.exit("this model does not work correctly")
if (seen[0] * seen[1]).sum(1).min() < 0.99:
    sys.exit("the graphics card and the processor give different answers")
