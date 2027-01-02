"""T01: the whole application with the network blocked by the operating system, not by a mock."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import snapshot
from test_media import generated, needs_ffmpeg, video  # noqa: F401

ISOLATE = ["unshare", "--user", "--map-root-user", "--net"]


def can_isolate():
    return bool(shutil.which("unshare")) and subprocess.run([*ISOLATE, "true"], capture_output=True).returncode == 0


@needs_ffmpeg
@pytest.mark.skipif(not can_isolate(), reason="needs Linux network namespaces")
def test_everything_works_without_a_network(video, state, tmp_path):  # noqa: F811
    here = Path(__file__).parent
    weights = tmp_path / "weights"
    weights.write_text("x")
    state.mkdir()
    (state / "providers.json").write_text(json.dumps({
        "profile": "local", "use": {"vision-tags": "probe"}, "providers": {"probe": {
            "type": "local", "capability": "vision-tags", "revision": "1", "weights": str(weights),
            "command": [sys.executable, str(here / "network_model.py")]}}}))
    before = snapshot(video)
    done = subprocess.run([*ISOLATE, sys.executable, str(here / "offline_run.py"), str(video), str(state), str(weights)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert result["blocked"]
    assert (result["scan"]["code"], result["verify"]["code"], result["duplicates"]["code"]) == (0, 0, 0)
    assert json.loads(result["analyze"]["out"])["metadata"]["ran"] == 1
    assert json.loads(result["tags"]["out"])["tags"]["ran"] == 1  # The model ran and found no network.
    assert result["missing_weights"]["code"] == 1
    assert "nothing was downloaded" in result["missing_weights"]["err"]
    assert json.loads(result["duplicates"]["out"])["groups_total"] == 1
    assert result["contacted_by_commands"] == []
    assert (result["preview"], result["play"]) == (200, 200)
    assert result["contacted_hosts"] == ["127.0.0.1"]  # Only this test's own requests to the review page.
    assert snapshot(video) == before
