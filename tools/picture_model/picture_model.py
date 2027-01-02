"""A picture model for Iksha: CLIP or SigLIP in ONNX format. Pictures and words become rows of numbers in one space.

Reads one JSON request per line and writes one JSON answer per line. It opens the files in the weights folder
and nothing else, and it never downloads. See PictureRequest in src/iksha/providers.py.
"""

import base64
import io
import json
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
from PIL import Image
from tokenizers import Tokenizer

# On Windows this library reports its use to the system by default, which may send it to Microsoft.
ort.disable_telemetry_events()

# How each family was trained to read words: length, filler, and the sentence around them.
WORDS = {"clip": (77, "<|endoftext|>", "a photo of {}"), "siglip": (64, "<pad>", "this is a photo of {}.")}


def open_model(folder: Path, use_gpu: bool) -> dict[str, ort.InferenceSession]:
    options = ort.SessionOptions()
    options.enable_mem_pattern = False  # DirectML needs both of these.
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.log_severity_level = 4

    def start(providers: list[str]) -> dict[str, ort.InferenceSession]:
        return {part: ort.InferenceSession(str(folder / f"{part}_model.onnx"), options, providers=providers)
                for part in ("vision", "text")}

    if use_gpu and "DmlExecutionProvider" in ort.get_available_providers():
        try:
            return start(["DmlExecutionProvider", "CPUExecutionProvider"])
        except Exception:  # Windows offers DirectML also without a usable graphics card. The processor is slower but works.
            pass
    return start(["CPUExecutionProvider"])


class Model:
    def __init__(self, folder: Path, use_gpu: bool = True):
        self.family = "clip" if json.loads((folder / "config.json").read_text("utf-8"))["model_type"] == "clip" else "siglip"
        self.look = json.loads((folder / "preprocessor_config.json").read_text("utf-8"))
        self.words = Tokenizer.from_file(str(folder / "tokenizer.json"))
        length, filler, self.sentence = WORDS[self.family]
        self.words.enable_truncation(length)
        self.words.enable_padding(length=length, pad_id=self.words.token_to_id(filler), pad_token=filler)
        self.runs = open_model(folder, use_gpu)

    def _run(self, part: str, inputs: dict) -> np.ndarray:
        run = self.runs[part]
        names = [o.name for o in run.get_outputs()]
        output = next(n for n in ("image_embeds", "text_embeds", "pooler_output") if n in names)
        return run.run([output], {i.name: inputs[i.name] for i in run.get_inputs()})[0]

    def pixels(self, jpeg: bytes) -> np.ndarray:
        picture = Image.open(io.BytesIO(jpeg)).convert("RGB")
        size, crop = self.look["size"], self.look.get("do_center_crop") and self.look["crop_size"]
        if isinstance(size, int):
            size = {"shortest_edge": size}
        if "shortest_edge" in size:
            scale = size["shortest_edge"] / min(picture.size)
            target = tuple(max(size["shortest_edge"], round(side * scale)) for side in picture.size)
        else:
            target = (size["width"], size["height"])
        picture = picture.resize(target, Image.Resampling(self.look["resample"]))
        if crop:
            wide, high = (crop, crop) if isinstance(crop, int) else (crop["width"], crop["height"])
            left, top = (picture.width - wide) // 2, (picture.height - high) // 2
            picture = picture.crop((left, top, left + wide, top + high))
        values = np.asarray(picture, np.float32) / 255
        values = (values - np.array(self.look["image_mean"], np.float32)) / np.array(self.look["image_std"], np.float32)
        return values.transpose(2, 0, 1)

    def answer(self, request: dict) -> dict:
        rows = []
        if request["frames"]:
            pictures = np.stack([self.pixels(base64.b64decode(f)) for f in request["frames"]])
            rows += self._run("vision", {"pixel_values": pictures}).tolist()
        if request["texts"]:
            read = self.words.encode_batch([self.sentence.format(" ".join(t.lower().split())) for t in request["texts"]])
            rows += self._run("text", {"input_ids": np.array([r.ids for r in read], np.int64),
                                       "attention_mask": np.array([r.attention_mask for r in read], np.int64)}).tolist()
        return {"vectors": rows, "processor": self.runs["vision"].get_providers()[0] == "CPUExecutionProvider"}


def main() -> None:
    model = None
    for line in sys.stdin.buffer:
        request = json.loads(line)
        model = model or Model(Path(request["weights"]), use_gpu="--cpu" not in sys.argv)
        print(json.dumps(model.answer(request)), flush=True)


if __name__ == "__main__":
    main()
