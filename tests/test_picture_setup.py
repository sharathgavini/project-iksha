"""Setting up the picture model. A server on this computer stands in for the internet, and small files for the model."""

import hashlib
import http.server
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import threading
import types
import zipfile
from pathlib import Path

import pytest

import iksha.setup
from iksha import media, web
from iksha.cli import main
from iksha.db import open_catalogue
from iksha.providers import SETTINGS_FILE, load_settings
from test_review import Client

TOOL = Path(__file__).parents[1] / "tools/picture_model"
FILES = {"config.json": b"{}", "onnx/vision_model.onnx": b"v" * 300_000, "onnx/text_model.onnx": b"t" * 200_000}


def packed(names):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as file:
        for name in names:
            file.writestr(name, name)
    return out.getvalue()


FFMPEG = packed(["f/LICENSE", "f/README.txt", "f/bin/ffmpeg.exe", "f/bin/ffprobe.exe", "f/bin/ffplay.exe", "../evil.exe"])


@pytest.fixture
def source():
    """Serves the files, also from the middle. `cut` ends each answer early, and `asked` lists what was wanted."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            name = self.path.split("/files/", 1)[1]
            asked.append((name, self.headers.get("Range")))
            data, start = files[name], int((self.headers.get("Range") or "bytes=0-")[6:-1])
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            self.wfile.write(data[start:][:server.cut])

        def log_message(self, *args):
            pass

    asked, files = [], {**FILES, "ffmpeg.zip": FFMPEG}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.cut, server.asked, server.files = None, asked, files
    server.address = f"http://127.0.0.1:{server.server_port}/files/"
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def setup(source, monkeypatch, tmp_path):
    module = iksha.setup
    monkeypatch.setattr(module, "SOURCE", source.address)
    monkeypatch.setattr(module, "FILES", {n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in FILES.items()})
    monkeypatch.setattr(module, "SPACE", 1000)
    monkeypatch.setattr(module, "FFMPEG", None)  # Tests of FFmpeg change this.
    monkeypatch.setattr(module, "no_model_here", lambda: None)

    def packages(folder):
        module.made.append(folder)
        return Path(sys.executable)
    monkeypatch.setattr(module, "made", [], raising=False)
    monkeypatch.setattr(module, "make_environment", packages)
    program = tmp_path / "program.py"
    program.write_text("import json, sys\nfor line in sys.stdin:\n    print(json.dumps({'vectors': [[1.0, 0.0]] * "
                       "len(json.loads(line)['texts'])}), flush=True)\n")
    monkeypatch.setattr(module, "PROGRAM", program)
    monkeypatch.setattr(module, "run", lambda state, answer="yes": module.setup(state, lambda question: answer), raising=False)
    return module


def test_a_model_is_downloaded_checked_and_selected(setup, source, state, capsys):
    assert setup.run(state) == 0
    provider = load_settings(state).select("picture-search")
    provider.check()
    provider.close()
    folder = Path(state) / "picture-search"
    assert {f.name: f.read_bytes() for f in (folder / "model").iterdir()} == {Path(n).name: d for n, d in FILES.items()}
    text = capsys.readouterr().out
    assert "Apache-2.0" in text and "huggingface.co" in text and "Let Iksha see videos" in text


@pytest.mark.parametrize("answer", ["", "n", "no", "maybe"])
def test_nothing_happens_without_a_clear_yes(setup, source, state, answer):
    assert setup.run(state, answer) == 1
    assert source.asked == [] and setup.made == [] and not Path(state).exists()


def test_nobody_there_to_answer_means_no(setup, source, state):
    def ask(question):
        raise EOFError
    assert setup.setup(state, ask) == 1 and source.asked == []


def test_a_wrong_file_is_refused_and_nothing_is_selected(setup, source, state, capsys):
    source.files["onnx/text_model.onnx"] = b"x" * 200_000
    assert setup.run(state) == 1
    assert not (Path(state) / SETTINGS_FILE).exists() and "not the expected file" in capsys.readouterr().err
    assert not list(Path(state).rglob("text_model*"))


def test_an_interrupted_download_continues(setup, source, state, capsys):
    source.cut = 100_000
    assert setup.run(state) == 1
    assert "Start this setup again" in capsys.readouterr().err and not (Path(state) / SETTINGS_FILE).exists()
    source.cut = None
    source.asked.clear()
    assert setup.run(state) == 0
    assert ("onnx/vision_model.onnx", "bytes=100000-") in source.asked and "config.json" not in [n for n, _ in source.asked]


def test_a_second_setup_downloads_nothing_again(setup, source, state):
    assert setup.run(state) == 0
    source.asked.clear()
    assert setup.run(state) == 0 and source.asked == []


def test_a_model_that_was_chosen_before_is_kept(setup, source, state, capsys):
    Path(state).mkdir()
    mine = {"profile": "local", "use": {"picture-search": "mine"}, "providers": {"mine": {
        "type": "local", "capability": "picture-search", "revision": "1", "command": ["x"], "weights": "y"}}}
    (Path(state) / SETTINGS_FILE).write_text(json.dumps(mine))
    assert setup.run(state) == 0
    assert json.loads((Path(state) / SETTINGS_FILE).read_text()) == mine and source.asked == [] and "mine" in capsys.readouterr().out


def test_other_settings_are_kept(setup, state):
    Path(state).mkdir()
    other = {"type": "local", "capability": "vision-tags", "revision": "1", "command": ["x"], "weights": "y"}
    (Path(state) / SETTINGS_FILE).write_text(json.dumps({"profile": "local", "use": {"vision-tags": "t"}, "providers": {"t": other}}))
    assert setup.run(state) == 0
    data = json.loads((Path(state) / SETTINGS_FILE).read_text())
    assert data["use"].keys() == {"vision-tags", "picture-search"} and data["providers"]["t"] == other


def test_a_model_that_does_not_run_is_not_selected(setup, state, capsys):
    setup.PROGRAM.write_text("raise SystemExit(3)")
    assert setup.run(state) == 1
    assert not (Path(state) / SETTINGS_FILE).exists() and "does not run" in capsys.readouterr().err


def test_a_crash_with_the_graphics_card_leads_to_the_processor(setup, state, capsys):
    works = setup.PROGRAM.read_text()
    setup.PROGRAM.write_text("import sys\nif '--cpu' not in sys.argv:\n    sys.exit('bad driver')\n" + works)
    assert setup.run(state) == 0
    entry = json.loads((Path(state) / SETTINGS_FILE).read_text())["providers"][setup.NAME]
    assert entry["command"][-1] == "--cpu"
    text = capsys.readouterr().out
    assert "bad driver" in text and "slower" in text


@pytest.mark.parametrize("processor", [True, False])
def test_the_page_says_when_the_processor_does_the_work(processor, setup, state, capsys):
    """The program may take the processor without a failure, for example on every Mac. Only the program knows."""
    setup.PROGRAM.write_text(setup.PROGRAM.read_text().replace("{'vectors'", f"{{'processor': {processor}, 'vectors'"))
    open_catalogue(state, create=True).close()
    assert setup.run(state) == 0
    assert ("slower" in capsys.readouterr().out) == processor
    server = web.serve(str(state))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        data = Client(server).get("/api/find/pictures")
        assert data["ready"] and data["processor"] is processor
    finally:
        server.shutdown()
        server.close()


def test_too_little_space_is_said_before_the_download(setup, source, state, monkeypatch, capsys):
    monkeypatch.setattr(setup, "SPACE", 10**18)
    assert setup.run(state) == 1
    assert source.asked == [] and "free space" in capsys.readouterr().err


@pytest.mark.skipif(not shutil.which("uv"), reason="needs uv")
def test_the_list_of_packages_fits_the_lock_file():
    made = subprocess.run(["uv", "export", "-q", "--locked", "--no-emit-project", "--no-header", "--project", str(TOOL)],
                          capture_output=True, check=True).stdout
    assert made.split() == (TOOL / "requirements.txt").read_bytes().split()


def test_the_page_names_the_setup_file_if_there_is_one(state, monkeypatch, tmp_path):
    open_catalogue(state, create=True).close()
    server = web.serve(str(state))
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        page = Client(server)
        assert "iksha setup" in page.get("/api/find/pictures")["reason"]
        (tmp_path / "python").mkdir()
        (tmp_path / "Set up picture search.cmd").touch()
        monkeypatch.setattr(sys, "executable", str(tmp_path / "python/python.exe"))
        assert "Set up picture search" in page.get("/api/find/pictures")["reason"]
    finally:
        server.shutdown()
        server.close()


# FFmpeg

@pytest.fixture
def without_ffmpeg(setup, source, monkeypatch, tmp_path):
    """A computer that has no FFmpeg yet. The files are not real programs."""
    monkeypatch.setattr(setup, "FFMPEG", ("9.1", [(source.address + "ffmpeg.zip", len(FFMPEG), hashlib.sha256(FFMPEG).hexdigest())]))
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.delenv("IKSHA_FFMPEG", raising=False)
    monkeypatch.delenv("IKSHA_FFPROBE", raising=False)
    monkeypatch.setattr(media, "own_tools", None)
    monkeypatch.setattr(setup, "tried", [], raising=False)
    monkeypatch.setattr(setup, "try_program", setup.tried.append)
    return setup


def answers(setup, state, *given):
    left = list(given)
    code = setup.setup(state, lambda question: left.pop(0))
    assert not left
    return code


def test_ffmpeg_is_downloaded_after_its_own_question(without_ffmpeg, source, state, tmp_path, capsys):
    assert answers(without_ffmpeg, state, "yes", "no") == 1
    folder = Path(state) / "ffmpeg"
    assert sorted(f.name for f in folder.iterdir()) == ["LICENSE", "README.txt", "ffmpeg.exe", "ffprobe.exe"]
    assert [n for n, _ in source.asked] == ["ffmpeg.zip"] and {f.name for f in without_ffmpeg.tried} == {"ffmpeg.exe", "ffprobe.exe"}
    assert not list(tmp_path.rglob("evil.exe")) and not list(Path(state).rglob("*.zip*"))
    text = capsys.readouterr().out
    assert "GPL" in text and source.address in text and "MB" in text


def test_ffmpeg_for_a_mac_is_two_separate_files(without_ffmpeg, source, state, monkeypatch):
    files = {"ffmpeg-darwin-arm64": b"m" * 5000, "ffprobe-darwin-arm64": b"p" * 4000}
    source.files.update(files)
    monkeypatch.setattr(without_ffmpeg, "FFMPEG", ("6.1.1", [
        (source.address + n, len(d), hashlib.sha256(d).hexdigest()) for n, d in files.items()]))
    assert answers(without_ffmpeg, state, "yes", "no") == 1
    folder = Path(state) / "ffmpeg"
    assert {f.name: f.read_bytes() for f in folder.iterdir()} == {"ffmpeg": b"m" * 5000, "ffprobe": b"p" * 4000}
    assert os.name == "nt" or os.access(folder / "ffmpeg", os.X_OK)


def test_an_old_mac_works_without_the_model(setup, source, state, monkeypatch, capsys):
    monkeypatch.setattr(setup, "no_model_here", lambda: "needs a newer Mac")
    assert setup.run(state) == 0
    assert source.asked == [] and not (Path(state) / SETTINGS_FILE).exists() and "newer Mac" in capsys.readouterr().out


def test_no_to_ffmpeg_still_offers_the_model(without_ffmpeg, source, state, capsys):
    assert answers(without_ffmpeg, state, "no", "yes") == 0
    assert "ffmpeg.zip" not in [n for n, _ in source.asked] and not (Path(state) / "ffmpeg").exists()
    assert "FFmpeg is still missing" in capsys.readouterr().out


def test_an_installed_ffmpeg_is_not_replaced(without_ffmpeg, source, state, monkeypatch):
    monkeypatch.setenv("IKSHA_FFMPEG", "mine")
    monkeypatch.setenv("IKSHA_FFPROBE", "mine")
    assert answers(without_ffmpeg, state, "no") == 1 and source.asked == []


def test_a_wrong_ffmpeg_is_refused(without_ffmpeg, source, state, capsys):
    source.files["ffmpeg.zip"] = b"x" * len(FFMPEG)
    assert answers(without_ffmpeg, state, "yes") == 1
    assert not (Path(state) / "ffmpeg").exists() and "not the expected file" in capsys.readouterr().err


def test_an_ffmpeg_that_does_not_start_is_not_kept(without_ffmpeg, state, monkeypatch, capsys):
    def broken(file):
        raise without_ffmpeg.SetupError("does not start")
    monkeypatch.setattr(without_ffmpeg, "try_program", broken)
    assert answers(without_ffmpeg, state, "yes") == 1
    assert not (Path(state) / "ffmpeg").exists() and "does not start" in capsys.readouterr().err


def test_iksha_uses_its_own_ffmpeg_only_if_there_is_no_other(state, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(media, "own_tools", None)
    monkeypatch.delenv("IKSHA_FFMPEG", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(media.ToolMissing):
        media.tool("ffmpeg")
    ending = ".exe" if os.name == "nt" else ""
    own, other = Path(state) / f"ffmpeg/ffmpeg{ending}", tmp_path / f"ffmpeg{ending}"
    own.parent.mkdir(parents=True)
    own.touch()
    open_catalogue(state, create=True).close()
    assert main(["--state", str(state), "summary"]) == 0
    assert media.tool("ffmpeg") == str(own)
    other.touch(mode=0o755)
    assert Path(media.tool("ffmpeg")) == other


# The command

def test_setup_is_a_command_that_asks(setup, source, state, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda question: "no")
    assert main(["--state", str(state), "setup"]) == 1 and source.asked == []


def test_yes_can_be_given_with_the_command(setup, source, state, monkeypatch):
    def ask(question):
        raise AssertionError("asked although the answer was given")
    monkeypatch.setattr("builtins.input", ask)
    assert main(["--state", str(state), "setup", "--yes"]) == 0
    assert load_settings(state).use["picture-search"]


def test_messages_name_the_command_without_a_windows_folder(state):
    open_catalogue(state, create=True).close()
    server = web.serve(str(state))
    try:
        assert "iksha setup" in web.search_pictures(server, open_catalogue(state), {})["reason"]
    finally:
        server.close()


@pytest.mark.skipif(not shutil.which("uv"), reason="needs uv")
def test_the_package_brings_the_model_program(tmp_path):
    """An installed Iksha has no folder "tools"."""
    subprocess.run(["uv", "build", "--wheel", "-q", "--out-dir", str(tmp_path), str(TOOL.parents[1])], check=True)
    [wheel] = tmp_path.glob("*.whl")
    with zipfile.ZipFile(wheel) as packed:
        for name in ("picture_model.py", "requirements.txt"):
            assert packed.read(f"iksha/picture_model/{name}") == (TOOL / name).read_bytes()


def test_the_model_runs_without_a_usable_graphics_card(monkeypatch, tmp_path):
    """Windows offers the interface for graphics cards even if there is none. Then opening the model fails."""
    asked = []

    def session(file, options, providers):
        asked.append(providers)
        if "DmlExecutionProvider" in providers:
            raise RuntimeError("no graphics card")
        return "ready"
    runtime = types.SimpleNamespace(
        disable_telemetry_events=lambda: None, SessionOptions=types.SimpleNamespace, InferenceSession=session,
        ExecutionMode=types.SimpleNamespace(ORT_SEQUENTIAL=0),
        get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"])
    for name, module in {"onnxruntime": runtime, "numpy": types.SimpleNamespace(ndarray=object), "PIL": types.SimpleNamespace(Image=None),
                         "tokenizers": types.SimpleNamespace(Tokenizer=None)}.items():
        monkeypatch.setitem(sys.modules, name, module)
    program = runpy.run_path(str(TOOL / "picture_model.py"))
    assert program["open_model"](tmp_path, use_gpu=True) == {"vision": "ready", "text": "ready"}
    assert asked[0][0] == "DmlExecutionProvider" and asked[-1] == ["CPUExecutionProvider"]
