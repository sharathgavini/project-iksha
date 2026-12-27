"""Tests of the speech program with a stand-in for the library's model. No weights are needed.

uv run --project tools/speech_model --group test pytest tools/speech_model
"""

import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import check
import speech_model


def part(start, end, text, no_speech_prob=0.1, avg_logprob=-0.2):
    return SimpleNamespace(start=start, end=end, text=text, no_speech_prob=no_speech_prob, avg_logprob=avg_logprob)


class StandIn:
    """Takes only the arguments that the program is meant to use, and answers what the test wants."""
    opened, heard, parts = [], [], []

    def __init__(self, path, *, device, compute_type, local_files_only):
        self.opened.append((path, device, compute_type, local_files_only))

    def transcribe(self, sound, **options):
        self.heard.append((sound, options))
        found = self.parts(sound) if callable(self.parts) else self.parts
        return (p for p in found), None  # The library gives a generator too.


@pytest.fixture
def library(monkeypatch):
    monkeypatch.setattr(speech_model, "WhisperModel", StandIn)
    for name in ("opened", "heard", "parts"):
        monkeypatch.setattr(StandIn, name, [])
    return StandIn


@pytest.fixture
def folder(tmp_path):
    for name in ("model.bin", "tokenizer.json"):
        (tmp_path / name).write_bytes(b"not a model")
    return tmp_path


def request(seconds, value=0.0):
    return {"audio": base64.b64encode(check.wav(np.full(int(seconds * 16000), value, np.float32))).decode()}


def test_answer_has_the_agreed_form(library, folder):
    library.parts = [part(np.float32(1.25), np.float64(3.5), " turn left "), part(4, 4.5, "  "), part(4.5, 4.8, "बारिश में")]
    answer = speech_model.Model(folder).answer(request(5, 0.5))
    assert answer == {"segments": [{"start": 1.25, "end": 3.5, "text": "turn left"}, {"start": 4.5, "end": 4.8, "text": "बारिश में"}]}
    assert json.loads(json.dumps(answer)) == answer
    assert library.opened == [(str(folder), "cpu", "int8", True)]
    [(sound, options)] = library.heard
    assert sound.dtype == np.float32 and sound.shape == (80000,) and abs(sound - 0.5).max() < 0.001
    assert options == {"vad_filter": True, "condition_on_previous_text": False, "beam_size": 5}


def test_silence_and_noise_give_an_empty_list(library, folder):
    model = speech_model.Model(folder)
    library.parts = [part(0, 2, "Thank you.", 0.9, -1.5)]
    assert model.answer(request(5)) == {"segments": []}
    assert model.answer(request(0)) == {"segments": []}
    # One sign alone is not enough: quiet speech and unclear speech are kept.
    library.parts = [part(0, 2, "quiet", 0.9, -0.3), part(2, 4, "unclear", 0.1, -1.5)]
    assert [s["text"] for s in model.answer(request(5))["segments"]] == ["quiet", "unclear"]


def test_times_stay_inside_the_sound(library, folder):
    library.parts = [part(-0.1, 2, "a"), part(3, 5.4, "b"), part(5.2, 5.4, "c"), part(4, 3, "d")]
    segments = speech_model.Model(folder).answer(request(5))["segments"]
    assert [(s["start"], s["end"]) for s in segments] == [(0.0, 2.0), (3.0, 5.0), (5.0, 5.0), (4.0, 4.0)]


def test_nothing_is_downloaded(library, folder, monkeypatch):
    monkeypatch.chdir(folder)
    for missing in ("small", "Systran/faster-whisper-small", folder / "gone", folder / "model.bin"):
        with pytest.raises(FileNotFoundError):
            speech_model.Model(Path(missing))
    # Without this file the library would fetch one from the internet, even with local_files_only.
    (folder / "tokenizer.json").unlink()
    with pytest.raises(FileNotFoundError):
        speech_model.Model(folder)
    assert library.opened == []


def test_other_sound_and_long_text_are_handled(library, folder):
    model = speech_model.Model(folder)
    with pytest.raises(ValueError):
        model.answer({"audio": base64.b64encode(check.wav(np.zeros(8000, np.float32), rate=8000)).decode()})
    library.parts = [part(0, 1, "x" * 10_001)]
    assert len(model.answer(request(5))["segments"][0]["text"]) == 10_000


def run(code, lines):
    """Starts the program as Iksha does: with few variables of the environment, and without a home folder."""
    env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG")}
    return subprocess.run([sys.executable, *code], input="".join(json.dumps(r) + "\n" for r in lines).encode(),
                          capture_output=True, env=env | {"HF_HUB_OFFLINE": "1"}, timeout=60)


def test_the_program_prints_only_answers(folder):
    program = Path(speech_model.__file__)
    done = run([str(program)], [{"weights": str(folder / "gone"), **request(1)}])
    assert done.returncode != 0 and done.stdout == b"" and b"nothing was downloaded" in done.stderr

    # A library that talks, in Python and below it, must not disturb the answers.
    noisy = f"""
import os, sys
sys.path[:0] = [{str(program.parent)!r}]
import speech_model, test_speech_model
class Noisy(test_speech_model.StandIn):
    parts = [test_speech_model.part(0, 1, "hello")]
    def transcribe(self, sound, **options):
        print("progress", flush=True)
        os.write(1, b"more progress")
        return super().transcribe(sound, **options)
speech_model.WhisperModel = Noisy
speech_model.main()
"""
    done = run(["-c", noisy], [{"weights": str(folder), **request(s)} for s in (2, 310)])
    assert done.returncode == 0, done.stderr
    line = b'{"segments": [{"start": 0.0, "end": 1.0, "text": "hello"}]}'
    assert done.stdout.splitlines() == [line, line]


def test_check_needs_the_words_and_no_invented_ones(library, folder, tmp_path, capsys):
    sound = tmp_path / "known.wav"
    sound.write_bytes(check.wav(np.full(16000, 0.25, np.float32)))
    # The stand-in hears the known sound, because it is the only one with a steady value.
    library.parts = staticmethod(lambda s: [part(0, 1, "Turn left, बारिश में!")] if s.min() == s.max() != 0 else [])
    check.main([str(folder), str(sound), "LEFT", "में"])
    assert "seconds of work per minute" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="lef"):
        check.main([str(folder), str(sound), "lef"])
    library.parts = [part(0, 1, "Turn left")]
    with pytest.raises(SystemExit, match="silence"):
        check.main([str(folder), str(sound), "left"])
