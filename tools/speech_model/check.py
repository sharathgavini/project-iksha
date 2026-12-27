"""Does a model work on this computer? A sound with known words, then silence and noise, and how long it takes.

uv run --project tools/speech_model python tools/speech_model/check.py WEIGHTS_FOLDER SOUND_FILE EXPECTED_WORDS...
"""

import base64
import io
import sys
import time
import unicodedata
import wave
from pathlib import Path

import numpy as np
from faster_whisper import decode_audio

from speech_model import RATE, Model

LONGEST = 310  # Seconds of sound that Iksha sends at once.


def wav(sound: np.ndarray, rate: int = RATE) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setparams((1, 2, rate, 0, "NONE", ""))
        file.writeframes((np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes())
    return out.getvalue()


def words(text: str) -> set[str]:
    """Whole words without punctuation. Vowel signs, as in Hindi, belong to the word."""
    return set("".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " " for c in text.casefold()).split())


def without_speech(seconds: int = 60) -> dict[str, np.ndarray]:
    """Rough imitations. Only sound of a real ride shows how the model behaves there."""
    n, chance = np.arange(seconds * RATE), np.random.default_rng(1)
    hiss = chance.normal(size=len(n))
    rumble = np.fft.irfft(np.fft.rfft(hiss) / np.maximum(np.fft.rfftfreq(len(n), 1 / RATE), 20), len(n))
    gusts = rumble / abs(rumble).max() * (0.6 + 0.4 * np.sin(2 * np.pi * 0.3 * n / RATE))
    engine = sum(np.sin(2 * np.pi * 90 * k * n / RATE) / k for k in range(1, 12)) / 4
    return {"silence": np.zeros(len(n)), "noise": hiss * 0.1, "noise like wind": gusts,
            "noise like an engine": engine + hiss * 0.02}


def hear(model: Model, sound: np.ndarray) -> str:
    segments = model.answer({"audio": base64.b64encode(wav(sound)).decode()})["segments"]
    return " ".join(s["text"] for s in segments)


def main(arguments: list[str]) -> None:
    if len(arguments) < 3:
        sys.exit(__doc__)
    folder, file, *expected = arguments
    known, model = decode_audio(file, RATE), Model(Path(folder))
    text = hear(model, known)
    print(f"heard: {text}")
    missing = words(" ".join(expected)) - words(text)
    if missing:
        sys.exit(f"these words were not heard: {', '.join(sorted(missing))}")
    for name, sound in without_speech().items():
        invented = hear(model, sound)
        if invented:
            sys.exit(f"the model invented words for {name}: {invented}")
        print(f"{name}: no words, as it should be")
    # Whisper always works on 30 seconds at once, so a short sound alone would look slower than it is.
    long = np.tile(known, -(-120 * RATE // len(known)))
    began = time.perf_counter()
    hear(model, long)
    speed = (time.perf_counter() - began) / (len(long) / RATE)
    print(f"{speed * 60:.1f} seconds of work per minute of sound, so about {speed * LONGEST:.0f} seconds for one request of "
          f"{LONGEST} seconds. The timeout in providers.json must be well above that, and can be at most 300.")


if __name__ == "__main__":
    main(sys.argv[1:])
