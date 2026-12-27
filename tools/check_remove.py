"""Update an installed Iksha, then remove it: python tools/check_remove.py IKSHA_PROGRAM

For the test machines on GitHub only, because it really removes Iksha. The catalogue must stay as it is.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

WINDOWS = os.name == "nt"
ROOT = Path(__file__).resolve().parents[1]
ELSEWHERE = r"%USERPROFILE%\other program"  # An entry with a variable, which must not be filled in.


def script(name: str, expect: int = 0) -> str:
    """Run it as a person would: the text comes through a pipe."""
    if WINDOWS:
        command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                   f"Get-Content -Raw {name}.ps1 | Invoke-Expression"]
        done = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
    else:
        with open(ROOT / f"{name}.sh") as file:
            done = subprocess.run(["sh"], stdin=file, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
    text = done.stdout.decode("utf-8", "replace")
    print(text, flush=True)
    assert bool(done.returncode) == bool(expect), f"{name} ended with {done.returncode}"
    return "".join(text.split())  # PowerShell breaks long lines anywhere.


def user_path() -> tuple[str, int]:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        return winreg.QueryValueEx(key, "Path")


def commands() -> str:
    """Everything that makes the command iksha known."""
    if WINDOWS:
        return user_path()[0]
    return "".join(f.read_text("utf-8", "replace") for f in Path.home().glob(".*") if f.is_file() and f.stat().st_size < 1_000_000)


def main(program: Path) -> None:
    state, place = Path(os.environ["IKSHA_STATE"]), program.parents[1]
    icon = Path.home() / "Desktop" / ("Project Iksha.cmd" if WINDOWS else "Project Iksha.command")

    def catalogue() -> str:
        return subprocess.run([str(program), "summary"], check=True, capture_output=True).stdout.decode("utf-8", "replace")

    def files() -> dict[str, str]:
        return {str(f.relative_to(state)): hashlib.sha256(f.read_bytes()).hexdigest() for f in state.rglob("*")
                if f.is_file() and "environment" not in f.relative_to(state).parts}

    if WINDOWS:
        import winreg
        value, _ = user_path()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", access=winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "Path", 0, winreg.REG_EXPAND_SZ, f"{value.rstrip(';')};{ELSEWHERE}")

    print("== Update", flush=True)
    before = catalogue()
    script("install")
    assert catalogue() == before and "3 files" in before, before

    print("== Not while Iksha is open", flush=True)
    assert str(place / "bin") in commands()
    running = subprocess.Popen([str(program), "review"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               env={**os.environ, "PYTHONUNBUFFERED": "1"})
    try:
        running.stdout.readline()
        assert "Ikshaisopen" in script("uninstall", expect=1)
        assert program.exists() and icon.exists() and str(place / "bin") in commands()
    finally:
        if WINDOWS:  # iksha.exe starts Python, and both have to end.
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(running.pid)], stdout=subprocess.DEVNULL, check=False)
        else:
            running.terminate()
        running.wait(30)
        running.stdout.close()

    print("== Remove", flush=True)
    kept = files()
    assert "".join(str(state).split()) in script("uninstall")
    assert files() == kept and "catalogue.iksha.db" in kept
    assert not place.exists() and not Path(f"{place}.old").exists() and not icon.exists()
    assert "project-iksha" not in commands()
    if WINDOWS:
        import winreg
        value, kind = user_path()
        assert value.endswith(ELSEWHERE) and kind == winreg.REG_EXPAND_SZ, (value, kind)
    assert "notinstalled" in script("uninstall", expect=1)
    print("Update and removal work, and the catalogue stayed")


if __name__ == "__main__":
    if len(sys.argv) != 2 or os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit(__doc__)
    sys.stdout.reconfigure(errors="backslashreplace")
    main(Path(sys.argv[1]).resolve() if WINDOWS else Path(os.path.abspath(sys.argv[1])))
