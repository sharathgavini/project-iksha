"""A speech model for Iksha: Whisper, run by faster-whisper on the processor. Sound becomes text with times.

Reads one JSON request per line and writes one JSON answer per line. It opens the files in the weights folder
and nothing else, and it never downloads. See TranscriptRequest in src/iksha/providers.py.
"""

import base64
import io
import json
import os
import sys
import wave
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

RATE = 16000
LONGEST_TEXT = 10_000  # Iksha refuses a longer text.


class Model:
    def __init__(self, folder: Path):
        # The library downloads a model if it gets a name instead of a folder. It also downloads tokenizer.json
        # if that is missing, and local_files_only does not stop this. So look before the library does.
        for name in ("model.bin", "tokenizer.json"):
            if not (folder / name).is_file():
                raise FileNotFoundError(f"{folder} has no {name}; nothing was downloaded")
        self.whisper = WhisperModel(str(folder), device="cpu", compute_type="int8", local_files_only=True)

    def answer(self, request: dict) -> dict:
        sound = samples(base64.b64decode(request["audio"]))
        length = len(sound) / RATE
        if not length:
            return {"segments": []}
        # No language is given, so it is detected for every request. The filter leaves out parts without speech.
        parts, _ = self.whisper.transcribe(sound, vad_filter=True, condition_on_previous_text=False, beam_size=5)
        segments = []
        for part in parts:  # The work happens here: the library gives a generator.
            text = part.text.strip()[:LONGEST_TEXT]
            if not text or part.no_speech_prob > 0.6 and part.avg_logprob < -1.0:
                continue
            start = min(max(float(part.start), 0.0), length)
            segments.append({"start": start, "end": min(max(float(part.end), start), length), "text": text})
        return {"segments": segments}


def samples(wav: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav)) as sound:
        if (sound.getframerate(), sound.getnchannels(), sound.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("the sound must be WAV with 16 kHz, one channel and 16 bit")
        return np.frombuffer(sound.readframes(sound.getnframes()), "<i2").astype(np.float32) / 32768


def main() -> None:
    # Only answers may reach the real output. Whatever a library prints goes to the error output instead.
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    model = None
    for line in sys.stdin.buffer:
        request = json.loads(line)
        model = model or Model(Path(request["weights"]))
        print(json.dumps(model.answer(request)), file=answers, flush=True)


if __name__ == "__main__":
    main()
