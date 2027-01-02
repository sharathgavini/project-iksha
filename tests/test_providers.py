import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from iksha import clips, providers
from iksha.cli import main
from iksha.media import METADATA
from iksha.providers import (
    ConfigError, EmbeddingRequest, Frame, Incompatible, TagRequest, TranscriptRequest, Unavailable, ask, parse_settings,
    tag_stage)
from iksha.stages import Analyzer, StageError
from test_media import analyse, generated, needs_ffmpeg, video  # noqa: F401

FAKE = [sys.executable, str(Path(__file__).with_name("fake_model.py"))]
PICTURE = TagRequest((Frame(0.5, b"\xff\xd8x"),), ("rain",))


def local(tmp_path, mode="good", name="tiny", **changes):
    weights = tmp_path / f"{name}.weights"
    weights.write_text(mode)
    entry = {"type": "local", "capability": "vision-tags", "revision": "1", "command": FAKE, "weights": str(weights)}
    return {name: {**entry, **changes}}


def remote(server, name="cloud", **changes):
    entry = {"type": "endpoint", "capability": "vision-tags", "revision": "1", "model": "m",
             "url": f"http://127.0.0.1:{server.server_port}/v1", "send": ["frames", "labels", "times"]}
    return {name: {**entry, **changes}}


def settings(entries, use, profile="local", capability="vision-tags"):
    return parse_settings({"profile": profile, "use": {capability: use}, "providers": entries})


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.seen.append((dict(self.headers), body))
            self.send_response(self.server.status)
            if self.server.status == 302:
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.end_headers()
            self.wfile.write(json.dumps({"tags": [{"rain": 0.25} for _ in body["frames"]]}).encode())

        def log_message(self, *args):
            pass

    mock = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    mock.seen, mock.status = [], 200
    threading.Thread(target=mock.serve_forever, args=(0.01,), daemon=True).start()
    yield mock
    mock.shutdown()
    mock.server_close()


# Contracts

def test_worked_examples_of_the_three_capabilities():
    assert PICTURE.parse({"tags": [{"rain": 1}]}) == {"tags": [{"time": 0.5, "scores": {"rain": 1.0}}]}
    speech = TranscriptRequest(b"RIFF", 10.0)
    assert speech.parse({"segments": [{"start": 1, "end": 2, "text": "left"}]})["segments"][0]["text"] == "left"
    assert EmbeddingRequest(("a", "b"), 2).parse({"vectors": [[0, 1], [1, 0]]}) == {"vectors": [[0, 1], [1, 0]]}


@pytest.mark.parametrize("request_, answer", [
    (PICTURE, {}), (PICTURE, {"tags": [{"snow": 1}]}), (PICTURE, {"tags": [{"rain": float("nan")}]}),
    (PICTURE, {"tags": [{"rain": True}]}), (PICTURE, {"tags": [{}, {}]}),
    (TranscriptRequest(b"", 10), {"segments": [{"start": 5, "end": 2, "text": "x"}]}),
    (TranscriptRequest(b"", 10), {"segments": [{"start": 5, "end": 20, "text": "x"}]}),
    (TranscriptRequest(b"", 10), {"segments": [{"start": 5, "end": 6, "text": 7}]}),
    (EmbeddingRequest(("a",), 3), {"vectors": [[1, 2]]}), (EmbeddingRequest(("a",), 1), {"vectors": [["1"]]}),
])
def test_invalid_answers_are_refused(request_, answer):
    with pytest.raises(StageError):
        request_.parse(answer)


@pytest.mark.parametrize("mode, error", [
    ("invented label", StageError), ("bad score", StageError), ("too few", StageError), ("wrong type", StageError),
    ("noise", StageError), ("crash", Unavailable),
])
def test_misbehaving_local_model(tmp_path, mode, error):
    provider = settings(local(tmp_path, mode), "tiny").select("vision-tags")
    with pytest.raises(error):
        ask(provider, PICTURE)


def test_hanging_local_model_is_stopped(tmp_path):
    provider = settings(local(tmp_path, "hang", timeout=0.3), "tiny").select("vision-tags")
    with pytest.raises(Unavailable, match="longer than"):
        ask(provider, PICTURE)


def test_incompatible_provider_is_refused_before_a_scan(media, state, tmp_path, monkeypatch, capsys):
    root, _ = media
    assert main(["--state", str(state), "scan", str(root)]) == 0
    entries = local(tmp_path, capability="transcription")
    (state / "providers.json").write_text(json.dumps(
        {"profile": "local", "use": {"vision-tags": "tiny"}, "providers": entries}))
    monkeypatch.setattr("iksha.enumerate.LocalFiles.open", None)  # Any read of a source would fail loudly.
    assert main(["--state", str(state), "analyze", "--tag", "rain"]) == 1
    assert "offers transcription, not vision-tags" in capsys.readouterr().err
    with pytest.raises(Incompatible):
        ask(settings(entries, "tiny", capability="transcription").select("transcription"), PICTURE)


@pytest.mark.parametrize("change", [
    {"profile": "cloud"}, {"extra": 1}, {"use": {"vision-tags": "nobody"}}, {"use": {"telepathy": "cloud"}},
    {"url": "http://example.com/v1"}, {"url": "ftp://127.0.0.1/"}, {"url": "https://user:pw@example.com/"},
    {"url": "https://example.com/?key=1"}, {"send": ["paths"]}, {"send": []}, {"timeout": 9999},
    {"credential_env": "sk-live-123"}, {"model": 5}, {"api_key": "x"},
])
def test_invalid_settings_fail_closed(server, change):
    data = {"profile": "custom", "use": {}, "providers": remote(server)}
    if change.keys() & {"profile", "extra", "use"}:
        data |= change
    else:
        data["providers"]["cloud"] |= change
    with pytest.raises(ConfigError):
        parse_settings(data)


# Endpoint

def test_endpoint_gets_authorised_fields_only(server, monkeypatch):
    chosen = settings(remote(server, credential_env="IKSHA_TEST_KEY"), "cloud", "custom")
    with pytest.raises(Unavailable, match="IKSHA_TEST_KEY"):
        chosen.select("vision-tags")
    monkeypatch.setenv("IKSHA_TEST_KEY", "secret-value")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")  # Must be ignored.
    provider = chosen.select("vision-tags")
    assert server.seen == []  # Selecting and checking contacts nobody.
    assert ask(provider, PICTURE)["tags"][0]["scores"] == {"rain": 0.25}
    headers, body = server.seen[0]
    assert set(body) == {"task", "model", "frames", "labels", "times"}
    assert headers["Authorization"] == "Bearer secret-value"
    assert "secret-value" not in repr(provider.info)
    with pytest.raises(ConfigError, match="not allowed to receive"):
        settings(remote(server, send=["labels"]), "cloud", "custom").select("vision-tags")
    assert len(server.seen) == 1


@pytest.mark.parametrize("status", [302, 401, 500])
def test_endpoint_failure_is_visible_and_not_redirected(server, status):
    server.status = status
    with pytest.raises(Unavailable, match=str(status)):
        ask(settings(remote(server), "cloud", "custom").select("vision-tags"), PICTURE)
    assert len(server.seen) == 1


# Local isolation

@needs_ffmpeg
def test_local_mode_with_missing_weights_contacts_nobody(video, state, db, server, tmp_path, monkeypatch, capsys):  # noqa: F811
    analyse(db, video)
    entries = {**local(tmp_path), **remote(server)}
    (tmp_path / "tiny.weights").unlink()

    def forbidden(*args, **kwargs):
        raise AssertionError("a connection was attempted")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    for use in ("tiny", "cloud"):
        (state / "providers.json").write_text(json.dumps(
            {"profile": "local", "use": {"vision-tags": use}, "providers": entries}))
        assert main(["--state", str(state), "analyze", "--tag", "rain"]) == 1
    errors = capsys.readouterr().err
    assert "not installed; nothing was downloaded" in errors and "the profile is local" in errors
    assert main(["--state", str(state), "providers"]) == 0
    assert main(["--state", str(state), "duplicates"]) == 0  # Everything else keeps working.
    assert server.seen == []


# As an analysis stage

@needs_ffmpeg
def test_switching_models_keeps_results_and_corrections(video, db, tmp_path):  # noqa: F811
    analyse(db, video)
    entries = {**local(tmp_path, name="one"), **local(tmp_path, name="two", revision="2")}
    one, two = (tag_stage(settings(entries, n).select("vision-tags"), ["rain", "pov"]) for n in ("one", "two"))
    ride = db.execute("SELECT content_id FROM stage_results WHERE stage='metadata' AND state='done'").fetchone()[0]
    mine = clips.save(db, ride, 1, 2, ["rain"])
    assert Analyzer(db, [METADATA, one]).run()["tags"]["ran"] == 1  # Two copies, one call.
    assert Analyzer(db, [METADATA, two]).run()["tags"]["ran"] == 1
    assert Analyzer(db, [METADATA, one]).run()["tags"] == {
        "ran": 0, "reused": 1, "failed": 0, "busy": 0, "blocked": 1, "unavailable": 0}  # The damaged file has no metadata.
    rows = [json.loads(r[0]) for r in db.execute("SELECT output FROM stage_results WHERE stage='tags'")]
    assert len(rows) == 2 and all(len(r["coverage"]) == 3 for r in rows)
    assert clips.listing(db)[0]["clip_id"] == mine
    (tmp_path / "one.weights").write_text("crash")  # Other weights are another model, so nothing is reused.
    changed = Analyzer(db, [METADATA, tag_stage(settings(entries, "one").select("vision-tags"), ["rain", "pov"])])
    assert changed.run()["tags"]["unavailable"] == 1
    assert "stopped without an answer" in changed.problems["tags"]
    assert providers.FIELDS.keys() == {"vision-tags", "transcription", "embeddings", "picture-search"}
