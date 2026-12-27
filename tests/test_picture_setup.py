"""Setting up the picture model. A server on this computer stands in for the internet, and small files for the model."""

import hashlib
import http.server
import importlib.util
import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from iksha import web
from iksha.db import open_catalogue
from iksha.providers import SETTINGS_FILE, load_settings
from test_review import Client

TOOL = Path(__file__).parents[1] / "tools/picture_model"
FILES = {"config.json": b"{}", "onnx/vision_model.onnx": b"v" * 300_000, "onnx/text_model.onnx": b"t" * 200_000}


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

    asked, files = [], dict(FILES)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.cut, server.asked, server.files = None, asked, files
    server.address = f"http://127.0.0.1:{server.server_port}/files/"
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def setup(source, monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("picture_setup", TOOL / "install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "SOURCE", source.address)
    monkeypatch.setattr(module, "FILES", {n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in FILES.items()})
    monkeypatch.setattr(module, "SPACE", 1000)

    def packages(folder):
        module.made.append(folder)
        return Path(sys.executable)
    module.made = []
    monkeypatch.setattr(module, "make_environment", packages)
    program = tmp_path / "program.py"
    program.write_text("import json, sys\nfor line in sys.stdin:\n    print(json.dumps({'vectors': [[1.0, 0.0]] * "
                       "len(json.loads(line)['texts'])}), flush=True)\n")
    monkeypatch.setattr(module, "PROGRAM", program)
    module.run = lambda state, answer="yes": module.main(["--state", str(state)], ask=lambda question: answer)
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
    assert setup.main(["--state", str(state)], ask=ask) == 1 and source.asked == []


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
        assert "no provider is selected" in page.get("/api/find/pictures")["reason"]
        (tmp_path / "python").mkdir()
        (tmp_path / "Set up picture search.cmd").touch()
        monkeypatch.setattr(sys, "executable", str(tmp_path / "python/python.exe"))
        assert "Set up picture search" in page.get("/api/find/pictures")["reason"]
    finally:
        server.shutdown()
        server.close()
