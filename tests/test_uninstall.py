"""Removing Iksha. The Windows file changes the registry, so it is only tried on GitHub (tools/check_remove.py)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import snapshot
from iksha import desktop
from iksha.db import FILE_NAME, open_catalogue

FILES = Path(__file__).parents[1]
pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs sh")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder as the installation leaves it, with things of other programs next to it."""
    home = tmp_path.resolve() / "My home"
    place = home / ".local/share/project-iksha"
    python = place / "tools/project-iksha/bin/python"
    for folder in (python.parent, place / "bin", home / "Desktop", home / ".local/share/other"):
        folder.mkdir(parents=True)
    (place / "uv").write_text("")
    (place / "bin/iksha").symlink_to(python)
    open_catalogue(home / ".local/state/iksha", create=True).close()
    monkeypatch.setattr(desktop.sys, "executable", str(python))
    desktop.make_icon(str(home / ".local/state/iksha"), home / "Desktop")
    line = f'# uv\nexport PATH="{place}/bin:$PATH"\n'
    (home / "dotfiles").write_text("before\n" + line + '# uv\nexport PATH="/other/bin:$PATH"\nafter\n')
    (home / ".zshenv").symlink_to("dotfiles")
    (home / ".bashrc").write_text(line)
    (home / ".profile").write_text("mine, without a line end")
    return home


def remove(home, yes=True, **more):
    env = {"PATH": os.environ["PATH"], "HOME": str(home), **({"IKSHA_YES": "1"} if yes else {}), **more}
    done = subprocess.run(["sh"], stdin=open(FILES / "uninstall.sh"), env=env, capture_output=True, text=True, timeout=30,
                          start_new_session=True)  # Without a terminal, so nobody can answer.
    return done.returncode, done.stdout + done.stderr


def icon(home):
    return home / "Desktop" / desktop.ICON_NAME


def test_everything_goes_except_the_catalogue_and_things_of_others(home):
    state = home / ".local/state/iksha"
    before = snapshot(state)
    code, text = remove(home)
    assert code == 0 and str(state) in text
    assert snapshot(state) == before and (state / FILE_NAME).exists()
    assert not (home / ".local/share/project-iksha").exists() and not icon(home).exists()
    assert (home / ".local/share/other").exists() and (home / ".zshenv").is_symlink()
    assert (home / "dotfiles").read_text() == 'before\n# uv\nexport PATH="/other/bin:$PATH"\nafter\n'
    assert (home / ".bashrc").read_text() == "" and (home / ".profile").read_text() == "mine, without a line end"
    assert remove(home)[0] == 1 and snapshot(state) == before  # A second time there is nothing to remove.


def test_nothing_goes_without_a_yes(home):
    before = snapshot(home)
    code, text = remove(home, yes=False)
    assert code == 0 and "Nothing was removed" in text and snapshot(home) == before


def test_a_catalogue_inside_the_program_folder_stops_the_removal(home):
    open_catalogue(home / ".local/share/project-iksha/my state", create=True).close()
    before = snapshot(home)
    code, text = remove(home)
    assert code == 1 and "my state" in text and snapshot(home) == before


def test_an_icon_of_another_iksha_stays_and_an_own_place_is_named(home, monkeypatch):
    own = home / "Own place"
    open_catalogue(own, create=True).close()
    icon(home).unlink()
    desktop.make_icon(str(own), home / "Desktop")
    shutil.copy2(icon(home), home / "Desktop/copy.command")  # Only the icon with the known name is looked at.
    code, text = remove(home)
    assert code == 0 and "Own place" in text and not icon(home).exists() and (own / FILE_NAME).exists()


def test_an_icon_that_starts_another_program_stays(home):
    icon(home).write_text(f"#!/bin/sh\n# {desktop.MARK}\n/elsewhere/python -P -m iksha --state /x start\n")
    assert remove(home)[0] == 0 and icon(home).exists()
