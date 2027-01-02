"""Set up FFmpeg and the search by picture: iksha setup

This is the only part of Iksha that downloads anything. It says what, asks first, and gets fixed versions only.
Everything goes into the folders "ffmpeg" and "picture-search" next to the catalogue. Windows itself is not changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from . import media, providers
from .stages import StageError, StageUnavailable

HERE = Path(__file__).resolve().parent / "picture_model"  # The package brings a copy of tools/picture_model.
if not HERE.is_dir():
    HERE = Path(__file__).resolve().parents[2] / "tools/picture_model"
PROGRAM = HERE / "picture_model.py"
NAME = "siglip2-base-patch16-224"
PAGE = "https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX"
REVISION = "dedd1e35000301332db9d8d769b3c0f9d5af72ad"
SOURCE = f"{PAGE}/resolve/{REVISION}/"
FILES = {  # Size and SHA-256. The large ones were compared with the page of the publisher.
    "config.json": (435, "e43a9f7692d3819886a82cb2097048258d444f123c67d37ec825f9345b019cf2"),
    "preprocessor_config.json": (394, "9b36b57ebaf20f09bf4c22100ccc21877ea6bfe5aead0c00c59f8af8ccefacfc"),
    "tokenizer.json": (34363039, "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322"),
    "onnx/vision_model.onnx": (371807752, "c0573e3f4140c3a7c4e9cc5912bd6b26a033b46a6a8e8af26cbea262b163bcad"),
    "onnx/text_model.onnx": (1129469657, "baf12d941beabafafb14f7b4adb38dc15be18681b964a84410ec53d9d65e6293"),
}
SPACE = 3_000_000_000
MAC = "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/"
# Version, and for each file its address, size and SHA-256 as the publisher shows them. Elsewhere, for example on Linux,
# the system brings its own FFmpeg.
FFMPEG = {
    ("win32", "AMD64"): ("9.1", [
        ("https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip", 119467219,
         "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd")]),
    ("darwin", "arm64"): ("6.1.1", [
        (MAC + "ffmpeg-darwin-arm64", 45568216, "a90e3db6a3fd35f6074b013f948b1aa45b31c6375489d39e572bea3f18336584"),
        (MAC + "ffprobe-darwin-arm64", 45528808, "bb2db6f5d8cef919da12fbf592119a987202a8c060a886f3cab091f9cab90b64")]),
    ("darwin", "x86_64"): ("6.1.1", [
        (MAC + "ffmpeg-darwin-x64", 78862176, "ebdddc936f61e14049a2d4b549a412b8a40deeff6540e58a9f2a2da9e6b18894"),
        (MAC + "ffprobe-darwin-x64", 78780408, "fa3add0ce901f7241abe0dfc0155d958fc834aca3f8ce61f87cc712ae669c1e0")]),
}.get((sys.platform, platform.machine()))
PROGRAMS = ("ffmpeg", "ffprobe", "ffmpeg.exe", "ffprobe.exe")


class SetupError(Exception):
    """Setup cannot go on. Nothing is selected."""


def digest(path: Path) -> str:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def download(url: str, size: int, expected: str, target: Path, part: Path) -> None:
    """One file, continued where an earlier try ended. It gets its real name only after its content was checked."""
    done = part.stat().st_size if part.exists() else 0
    if done < size:
        request = urllib.request.Request(url, headers={"User-Agent": "picture-setup"})
        if done:
            request.add_header("Range", f"bytes={done}-")
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                done = done if answer.status == 206 else 0  # Otherwise the answer begins at the start again.
                with open(part, "ab" if done else "wb") as out:
                    while done <= size and (block := answer.read(1 << 20)):
                        out.write(block)
                        done += len(block)
                        if sys.stdout.isatty():  # In a log, every step would be a line.
                            print(f"\r  {target.name}: {done / 1e6:,.1f} of {size / 1e6:,.1f} MB", end="", flush=True)
            print(f"\r  {target.name}: {done / 1e6:,.1f} of {size / 1e6:,.1f} MB")
        except OSError as error:
            raise SetupError(f"\nThe download stopped: {error}. Start this setup again to continue it.") from error
        if done < size:
            raise SetupError(f"The download of {target.name} ended too early. Start this setup again to continue it.")
    if digest(part) != expected:
        part.unlink()
        raise SetupError(f"{target.name} is not the expected file, so it was deleted. Try again later.")
    os.replace(part, target)


def agreed(ask: Callable[[str], str]) -> bool:
    try:
        answer = ask("Download and set up? Type yes: ")
    except EOFError:  # Nobody is there to answer.
        answer = ""
    if answer.strip().lower() in ("y", "yes"):
        return True
    print("Nothing was downloaded or changed.\n")
    return False


def check_space(folder: Path, needed: int) -> None:
    existing = next(p for p in (folder, *folder.parents) if p.exists())
    if shutil.disk_usage(existing).free < needed:
        raise SetupError(f"There is not enough free space. Setup needs about {needed / 1e9:.1f} GB.")


def has_ffmpeg() -> bool:
    try:
        return bool(media.tool("ffmpeg") and media.tool("ffprobe"))
    except media.ToolMissing:
        return False


def try_program(file: Path) -> None:
    try:
        subprocess.run([str(file), "-version"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise SetupError(f"{file.name} does not start on this computer, so FFmpeg was not set up.") from error


def unpack(file: Path, ready: Path) -> None:
    """Only the two programs and their licence, and never at a place that a zip chooses."""
    if file.suffix != ".zip":
        os.replace(file, ready / file.name.split("-", 1)[0])
        return
    with zipfile.ZipFile(file) as packed:
        for name in packed.namelist():
            if (short := name.rsplit("/", 1)[-1]) in (*PROGRAMS, "LICENSE", "README.txt"):
                with packed.open(name) as source, open(ready / short, "wb") as out:
                    shutil.copyfileobj(source, out)


def install_ffmpeg(state: Path, ask: Callable[[str], str]) -> None:
    """FFmpeg for Iksha only. An installed one is always kept and used."""
    if FFMPEG is None or has_ffmpeg():
        return
    version, files = FFMPEG
    folder, work = state / "ffmpeg", state / "ffmpeg-download"
    print("FFmpeg is missing. Iksha needs it for previews, for dates and lengths of videos, and to see what videos show.\n\n"
          f"  Program   FFmpeg {version}, licence GPL, {sum(size for _, size, _ in files) / 1e6:.0f} MB to download\n"
          f"  From      {files[0][0]}\n"
          f"  Goes to   {folder}\n\n"
          "Only Iksha uses it. It is not installed for the whole computer.")
    if not agreed(ask):
        return
    check_space(folder, 600_000_000)
    ready = work / "ready"
    shutil.rmtree(ready, ignore_errors=True)
    ready.mkdir(parents=True)
    try:
        for url, size, expected in files:
            file = work / url.rsplit("/", 1)[-1]
            if not (file.exists() and digest(file) == expected):
                download(url, size, expected, file, work / f"{file.name}.part")
        for url, _, _ in files:
            unpack(work / url.rsplit("/", 1)[-1], ready)
        for program in PROGRAMS:
            if (file := ready / program).exists():
                file.chmod(0o755)
                try_program(file)
        shutil.rmtree(folder, ignore_errors=True)  # Only an incomplete one can be here.
        os.replace(ready, folder)
    finally:
        if not list(work.glob("*.part")):  # An interrupted download is kept, to continue it.
            shutil.rmtree(work, ignore_errors=True)
    print("FFmpeg works.\n")


def no_model_here() -> str | None:
    """The program that runs the model exists only for newer Macs."""
    if sys.platform == "darwin" and (platform.machine() != "arm64" or int(platform.mac_ver()[0].split(".")[0]) < 14):
        return "The search by picture needs a Mac with an Apple chip and macOS 14 or newer. Everything else works on this Mac."
    return None


def make_environment(folder: Path) -> Path:
    """The packages that run the model, away from every other Python. Each one must have the listed fingerprint."""
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    wanted, mark = HERE / "requirements.txt", folder / "made-by-iksha.txt"
    made = f"{digest(wanted)} {sys.version} {sys.executable}"  # It stops working if this Python is moved.
    if python.exists() and mark.exists() and mark.read_text("utf-8") == made:
        return python
    print("Getting the packages that run the model ...", flush=True)
    try:
        subprocess.run([sys.executable, "-m", "venv", "--clear", str(folder)], check=True)
        subprocess.run([str(python), "-m", "pip", "install", "--isolated", "--disable-pip-version-check", "--quiet",
                        "--require-hashes", "--only-binary", ":all:", "-r", str(wanted)], check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise SetupError("The packages could not be installed. Close Iksha, check the internet connection and start this setup again.") from error
    mark.write_text(made, "utf-8")
    return python


def read_settings(state: Path) -> dict:
    providers.load_settings(state)  # Refuses a broken file, so that it is not written over.
    try:
        return json.loads((state / providers.SETTINGS_FILE).read_bytes())
    except FileNotFoundError:
        return json.loads(json.dumps(providers.DEFAULT))


def try_model(settings: dict) -> bool:
    """Ask the model something. True if it says that the processor did the work."""
    provider = providers.parse_settings(settings).select("picture-search")
    try:
        request = providers.PictureRequest((), ("a dog",))
        providers.ask(provider, request)  # This checks the answer, but passes on only the numbers.
        return provider.answer(request).get("processor") is True
    finally:
        provider.close()


def reason(entry: dict) -> str:
    """What the program itself says. Iksha hides that in normal use, because it could contain private words."""
    request = json.dumps({"task": "picture-search", "weights": entry["weights"], "frames": [], "texts": ["a dog"]})
    try:
        done = subprocess.run(entry["command"], input=request.encode() + b"\n", capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        return str(error)
    lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
    return f"exit code {done.returncode}" + (f", {lines[-1][:300]}" if lines else "")


def choose_way(settings: dict) -> None:
    """The graphics card first, then the processor. A bad driver can end the whole program, so each gets its own start."""
    entry = settings["providers"][NAME]
    try:
        if try_model(settings):  # The page also looks for --cpu, to say that this takes longer.
            entry["command"].append("--cpu")
            print("There is no graphics card that the model can use. The processor does the work, which is slower.")
        return
    except (StageError, StageUnavailable):
        first = reason(entry)
    entry["command"].append("--cpu")
    try:
        try_model(settings)
    except (StageError, StageUnavailable) as error:
        raise SetupError(f"The model does not run on this computer: {error}. It was not selected.\n"
                         f"  First try: {first}\n  Processor only: {reason(entry)}") from error
    print(f"The graphics card could not be used ({first}). The processor does the work, which is slower.")


def install(state: Path, ask: Callable[[str], str]) -> int:
    if reason := no_model_here():
        print(reason)
        return 0
    folder = state / "picture-search"
    model, environment, parts = folder / "model", folder / "environment", folder / "download"
    settings = read_settings(state)
    chosen = settings["use"].get("picture-search")
    if chosen and settings["providers"][chosen].get("weights") != str(model):
        print(f"A picture model is already chosen: {chosen}. Nothing was changed.")
        return 0
    missing = {name: entry for name, entry in FILES.items()
               if not ((file := model / Path(name).name).exists() and digest(file) == entry[1])}
    size = sum(entry[0] for entry in missing.values())
    print("This sets up the search by what videos show.\n\n"
          f"  Model     SigLIP 2, licence Apache-2.0, {size / 1e9:.1f} GB to download\n"
          f"  From      {PAGE}\n"
          "  Packages  about 0.1 GB from pypi.org, with their own licences\n"
          f"  Goes to   {folder}\n\n"
          "Only this setup uses the internet. Your files and searches stay on this computer.")
    if not agreed(ask):
        return 1
    if missing:
        check_space(folder, SPACE)
    for place in (model, parts):
        place.mkdir(parents=True, exist_ok=True)
    python = make_environment(environment)
    for name, (length, expected) in missing.items():
        file = Path(name).name
        download(SOURCE + name, length, expected, model / file, parts / f"{file}.part")
    program = folder / "picture_model.py"
    shutil.copyfile(PROGRAM, program)
    settings["providers"][NAME] = {
        "type": "local", "capability": "picture-search", "revision": REVISION,
        "command": [str(python), "-P", str(program)], "weights": str(model), "timeout": 300}
    settings["use"]["picture-search"] = NAME
    print("Trying the model ...", flush=True)
    choose_way(settings)
    fresh = state / f"{providers.SETTINGS_FILE}.new"
    fresh.write_text(json.dumps(settings, indent=1), "utf-8")
    os.replace(fresh, state / providers.SETTINGS_FILE)
    print("\nThe model works. Open Iksha with \"iksha start\", go to Find and press \"Let Iksha see videos\".")
    if not has_ffmpeg():
        print("FFmpeg is still missing. Iksha needs it to read pictures from videos.")
    return 0


def setup(state: str | Path, ask: Callable[[str], str]) -> int:
    state = Path(os.path.abspath(state))
    try:
        if not (3, 12) <= sys.version_info[:2] <= (3, 13):
            raise SetupError("This setup needs Python 3.12 or 3.13. With uv, add --python 3.12 when you install Iksha.")
        media.use_tools(state)
        install_ffmpeg(state, ask)
        return install(state, ask)
    except (SetupError, providers.ConfigError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
