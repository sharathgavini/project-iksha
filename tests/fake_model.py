"""A stand-in for a local model. It proves the wiring only and recognises nothing."""

import json
import sys

request = json.loads(sys.stdin.readline())
mode = open(request["weights"]).read()
answers = {
    "good": {"tags": [{label: 0.5 for label in request["labels"]} for _ in request["frames"]]},
    "invented label": {"tags": [{"delete everything": 1} for _ in request["frames"]]},
    "bad score": {"tags": [{request["labels"][0]: 7} for _ in request["frames"]]},
    "too few": {"tags": []},
    "wrong type": [1, 2],
}
if mode == "crash":
    raise SystemExit(3)
if mode == "hang":
    import time
    time.sleep(60)
print("no json here" if mode == "noise" else json.dumps(answers[mode]))
