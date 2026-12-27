"""Build a Windows folder that starts Iksha without installing anything: python tools/windows/build.py OUT_FOLDER

It makes OUT_FOLDER/project-iksha-windows and a zip of it. It needs uv 0.14 or newer and the internet, and also works on other systems.
The licence texts of all parts are in the folder "licences". Do not publish the result without the owner (O01).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[1]
NAME = "project-iksha-windows"
# One exact version, so that every computer builds the same folder. After a change, compare the texts in "licences" with
# the same release of python-build-standalone and of Python.
PYTHON = "cpython-3.12.16-windows-x86_64-none"
# Libraries inside this Python, and the text that belongs to each. Others are built into the .pyd files, which cannot
# be seen from outside: bzip2, expat, liblzma and mpdecimal. python-parts.rst lists code inside Python itself.
LIBRARIES = {
    "python": "LICENSE-Python.txt", "vcruntime": "LICENSE-Python.txt", "libcrypto": "licences/openssl-3.txt",
    "libssl": "licences/openssl-3.txt", "libffi": "licences/libffi.txt", "sqlite": "licences/sqlite.txt",
    "tcl": "licences/tcl.txt", "tk": "licences/tcl.txt", "tix": "licences/tix.txt", "zlib": "licences/zlib.txt"}


def windows_text(raw: bytes) -> bytes:
    """Windows can misread a .cmd file with other line ends, and Git may have changed them."""
    return raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def leave_out(folder: str, names: list[str]) -> list[str]:
    """Bytecode is made again when needed. On other systems uv adds a link that leads out of the folder."""
    return [name for name in names if name == "__pycache__" or Path(folder, name).is_symlink()]


def check_libraries(target: Path) -> None:
    """A newer Python may bring a library whose licence nobody has looked at."""
    for file in (target / "python").rglob("*.dll"):
        text = next((text for start, text in LIBRARIES.items() if file.name.lower().startswith(start)), None)
        if text is None or not (target / text).is_file():
            raise SystemExit(f"Add the licence of {file.name} first")


def build(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit(f"{out} is not empty. Choose a new folder, because nothing is deleted here.")
    target = out / NAME
    with tempfile.TemporaryDirectory(prefix="iksha-build-", ignore_cleanup_errors=True) as temp:
        pythons, wheels = Path(temp, "python"), Path(temp, "wheel")
        # Neither the registry nor the user's own Python folder is touched.
        subprocess.run(["uv", "python", "install", PYTHON, "--install-dir", str(pythons), "--no-bin", "--no-registry"],
                       check=True)
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(wheels), str(REPOSITORY)], check=True)
        # uv may add a second name for the same folder, so the real one is looked up.
        [python] = {folder.resolve() for folder in pythons.glob("cpython-*")}
        shutil.copytree(python, target / "python", ignore=leave_out)
        # Unpacking is enough for a wheel without dependencies. An installer would add the path of this computer.
        [wheel] = wheels.glob("project_iksha-*.whl")
        with zipfile.ZipFile(wheel) as packed:
            packed.extractall(target / "python/Lib/site-packages")
    for name in ("Setup.cmd", "Set up picture search.cmd"):
        (target / name).write_bytes(windows_text((HERE / name).read_bytes()))
    # Only the small programs. The model itself is downloaded later, if the person wants it.
    (target / "picture_model").mkdir()
    for name in ("install.py", "picture_model.py", "requirements.txt"):
        shutil.copyfile(REPOSITORY / "tools/picture_model" / name, target / "picture_model" / name)
    shutil.copyfile(REPOSITORY / "LICENSE", target / "LICENSE")
    shutil.copyfile(target / "python/LICENSE.txt", target / "LICENSE-Python.txt")
    shutil.copytree(HERE / "licences", target / "licences")
    check_libraries(target)
    return Path(shutil.make_archive(str(target), "zip", out, NAME))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    made = build(Path(sys.argv[1]).resolve())
    print(f"Made {made} ({made.stat().st_size / 1e6:.0f} MB)")
