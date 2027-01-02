"""Interchangeable inference providers. A prototype: decision D07 on adapter design is open.

Three rules hold for every provider. It is selected by name and never replaced by another one.
It is checked before any media is read. Its answer is untrusted until it has been validated.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import math
import os
import re
import ssl
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from .media import picture_input, run_tool
from .stages import Stage, StageError, StageInput, StageUnavailable

MAX_ANSWER = 5_000_000
MAX_TIMEOUT = 300


class ConfigError(ValueError):
    """The provider settings are unusable. Nothing runs until they are corrected."""


class Incompatible(ConfigError):
    """The provider cannot do what it was selected for."""


class Unavailable(StageUnavailable):
    """The selected provider cannot answer now, for example because its weights are missing."""


# What each capability takes and returns

@dataclass(frozen=True, slots=True)
class Frame:
    time: float
    jpeg: bytes


@dataclass(frozen=True, slots=True)
class TagRequest:
    """Pictures in, scores for a fixed list of labels out. The labels have no order in time."""
    frames: tuple[Frame, ...]
    labels: tuple[str, ...]
    capability = "vision-tags"

    def fields(self) -> dict:
        return {"labels": list(self.labels), "times": [f.time for f in self.frames],
                "frames": [base64.b64encode(f.jpeg).decode() for f in self.frames]}

    def parse(self, answer: dict) -> dict:
        """One entry per frame: {"tags": [{"rain": 0.9}, ...]}. Labels that were not asked for are refused."""
        rows = _list(answer, "tags", len(self.frames))
        out = []
        for frame, row in zip(self.frames, rows, strict=True):
            if not isinstance(row, dict) or not row.keys() <= set(self.labels):
                raise StageError("the provider returned labels that were not asked for")
            out.append({"time": frame.time, "scores": {name: _number(score, 0, 1) for name, score in sorted(row.items())}})
        return {"tags": out}


@dataclass(frozen=True, slots=True)
class TranscriptRequest:
    """Sound in, timed words out. The text is free, so only its times can be checked."""
    wav: bytes
    duration: float
    capability = "transcription"

    def fields(self) -> dict:
        return {"audio": base64.b64encode(self.wav).decode()}

    def parse(self, answer: dict) -> dict:
        out = []
        for part in _list(answer, "segments"):
            if not isinstance(part, dict) or not isinstance(part.get("text"), str) or len(part["text"]) > 10_000:
                raise StageError("the provider returned an invalid transcript")
            start = _number(part.get("start"), 0, self.duration)
            out.append({"start": start, "end": _number(part.get("end"), start, self.duration), "text": part["text"]})
        return {"segments": out}


@dataclass(frozen=True, slots=True)
class EmbeddingRequest:
    """Texts in, vectors out. Vectors mean nothing outside the space of the model that made them."""
    texts: tuple[str, ...]
    dimensions: int
    capability = "embeddings"

    def fields(self) -> dict:
        return {"texts": list(self.texts)}

    def parse(self, answer: dict) -> dict:
        rows = _list(answer, "vectors", len(self.texts))
        if any(not isinstance(r, list) or len(r) != self.dimensions for r in rows):
            raise StageError("the provider returned vectors of the wrong length")
        return {"vectors": [[_number(v, -1e6, 1e6) for v in row] for row in rows]}


@dataclass(frozen=True, slots=True)
class PictureRequest:
    """Pictures and texts in, one vector for each out, first those of the pictures. All lie in one space."""
    frames: tuple[Frame, ...]
    texts: tuple[str, ...]
    capability = "picture-search"

    def fields(self) -> dict:
        return {"texts": list(self.texts), "frames": [base64.b64encode(f.jpeg).decode() for f in self.frames]}

    def parse(self, answer: dict) -> dict:
        rows = _list(answer, "vectors", len(self.frames) + len(self.texts))
        if any(not isinstance(r, list) or not 1 <= len(r) <= 4096 or len(r) != len(rows[0]) for r in rows):
            raise StageError("the provider returned vectors of the wrong length")
        return {"vectors": [[_number(v, -1e6, 1e6) for v in row] for row in rows]}


Request = TagRequest | TranscriptRequest | EmbeddingRequest | PictureRequest
FIELDS = {"picture-search": {"texts", "frames"}, "vision-tags": {"labels", "times", "frames"}, "transcription": {"audio"}, "embeddings": {"texts"}}


def _list(answer: dict, name: str, length: int | None = None) -> list:
    value = answer.get(name)
    if not isinstance(value, list) or len(value) > 100_000 or (length is not None and len(value) != length):
        raise StageError(f"the provider returned an invalid list of {name}")
    return value


def _number(value: object, low: float, high: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise StageError("the provider returned a number outside the allowed range")
    return round(float(value), 6)


# Providers

@dataclass(frozen=True, slots=True)
class Info:
    name: str
    capability: str
    revision: str
    destination: str  # "this computer" or the host that receives data.
    sends: tuple[str, ...]  # Fields that leave this computer.
    identity: dict = field(default_factory=dict)  # Part of the key of every result.


class Provider(Protocol):
    info: Info

    def check(self) -> None:
        """Raise Unavailable if the provider cannot answer. Must not contact anything."""

    def answer(self, request: Request) -> dict: ...

    def close(self) -> None:
        """Free what the provider holds. It starts again when it is asked again."""


def ask(provider: Provider, request: Request) -> dict:
    """The only way to use a provider: checks the capability first and validates the answer after."""
    if request.capability != provider.info.capability:
        raise Incompatible(f"{provider.info.name} offers {provider.info.capability}, not {request.capability}")
    answer = provider.answer(request)
    if not isinstance(answer, dict):
        raise StageError("the provider returned something other than an object")
    return request.parse(answer)


class LocalProcess:
    """A model in a child process. It reads one JSON request per line and writes one JSON answer per line.

    It stays open between requests, because loading a model takes much longer than using it.
    """

    def __init__(self, name: str, capability: str, command: list[str], weights: str, revision: str, timeout: float):
        self.command, self.weights, self.timeout = command, Path(weights), timeout
        self._digest: str | None = None
        self._base = (name, capability, revision)
        self._process: subprocess.Popen | None = None
        self._used = False
        self._lock = threading.Lock()

    @property
    def info(self) -> Info:
        name, capability, revision = self._base
        return Info(name, capability, revision, "this computer", (), {"weights": self._weights_digest()})

    def check(self) -> None:
        self._weights_digest()

    def _weights_digest(self) -> str:
        """The hash of the weights: one file, or a folder with all files that belong to the model."""
        if self._digest is None:
            try:
                files = sorted(f for f in self.weights.iterdir() if f.is_file()) if self.weights.is_dir() else [self.weights]
                hashes = []
                for file in files:
                    with open(file, "rb") as handle:
                        hashes.append(hashlib.file_digest(handle, "sha256").hexdigest())
                if not hashes:
                    raise FileNotFoundError(self.weights)
            except OSError as error:
                raise Unavailable(f"the weights of {self._base[0]} are not installed; nothing was downloaded") from error
            self._digest = hashes[0] if files == [self.weights] else hashlib.sha256(
                "\n".join(f"{h} {f.name}" for h, f in zip(hashes, files, strict=True)).encode()).hexdigest()
        return self._digest

    def _start(self) -> subprocess.Popen:
        # No proxies, tokens or other settings are passed on. The flags keep common libraries offline.
        environment = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG")}
        environment |= {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
        try:
            return subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            raise Unavailable(f"{self._base[0]} could not be started") from error

    def answer(self, request: Request) -> dict:
        body = json.dumps({"task": request.capability, "weights": str(self.weights), **request.fields()}).encode() + b"\n"
        with self._lock:
            line = self._exchange(body) if self._used else None
            # A program may end after each answer. Then the next request starts it again, once.
            return _decode(line or self._exchange(body))

    def _exchange(self, body: bytes) -> bytes | None:
        """One line out and one line in. None if a process that was used before has ended."""
        again, self._used = self._used, False
        self._process = process = self._process or self._start()
        expired = threading.Event()
        timer = threading.Timer(self.timeout, lambda: (expired.set(), process.kill()))
        writer = threading.Thread(target=_feed, args=(process.stdin, body), daemon=True)
        timer.start()
        writer.start()
        try:
            line = process.stdout.readline(MAX_ANSWER + 1)
            code = 0 if line.endswith(b"\n") or len(line) > MAX_ANSWER else process.wait()
        except BaseException:
            self._end()
            raise
        finally:
            timer.cancel()
        if line.endswith(b"\n") and not expired.is_set():
            writer.join()
            self._used = True
            return line
        self._end()
        if expired.is_set():
            raise Unavailable(f"{self._base[0]} took longer than {self.timeout:.0f} seconds")
        if again and not line:
            return None
        if code or not line:
            raise Unavailable(f"{self._base[0]} stopped without an answer")
        return line

    def _end(self) -> None:
        process, self._process, self._used = self._process, None, False
        if process:
            process.kill()
            process.wait()
            process.stdout.close()
            try:
                process.stdin.close()
            except OSError:
                pass  # It ended before it had read everything.

    def close(self) -> None:
        with self._lock:
            self._end()


def _feed(pipe, body: bytes) -> None:
    try:
        pipe.write(body)
        pipe.flush()
    except (OSError, ValueError):
        pass  # The process ended early. Its exit code tells the rest.


class Endpoint:
    """A server that the owner selected by address. No redirects, proxies or retries."""

    def __init__(self, name: str, capability: str, url: str, model: str, revision: str, send: list[str],
                 credential_env: str | None, timeout: float):
        self.url, self.model, self.credential_env, self.timeout = urlsplit(url), model, credential_env, timeout
        self.info = Info(name, capability, revision, self.url.netloc, tuple(sorted(send)), {"model": model, "url": url})

    def close(self) -> None:
        pass  # Every request has its own connection.

    def check(self) -> None:
        if self.credential_env and not os.environ.get(self.credential_env):
            raise Unavailable(f"{self.info.name} needs the variable {self.credential_env}")

    def answer(self, request: Request) -> dict:
        self.check()
        data = request.fields()
        if not data.keys() <= set(self.info.sends):
            raise ConfigError(f"{self.info.name} is not allowed to receive: {sorted(data.keys() - set(self.info.sends))}")
        headers = {"Content-Type": "application/json"}
        if self.credential_env:
            headers["Authorization"] = f"Bearer {os.environ[self.credential_env]}"
        kind = {"timeout": self.timeout}
        connection = (http.client.HTTPSConnection(self.url.netloc, context=ssl.create_default_context(), **kind)
                      if self.url.scheme == "https" else http.client.HTTPConnection(self.url.netloc, **kind))
        try:
            connection.request("POST", self.url.path or "/", json.dumps(
                {"task": request.capability, "model": self.model, **data}).encode(), headers)
            response = connection.getresponse()
            body = response.read(MAX_ANSWER + 1)
        except (OSError, http.client.HTTPException) as error:
            raise Unavailable(f"{self.info.name} did not answer") from error
        finally:
            connection.close()
        if response.status != 200:
            raise Unavailable(f"{self.info.name} answered with status {response.status}")
        return _decode(body)


def _decode(raw: bytes) -> dict:
    if len(raw) > MAX_ANSWER:
        raise StageError("the provider returned too much data")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise StageError("the provider did not return JSON") from error


# Settings

_COMMON = {"type", "capability", "revision", "timeout"}
_KEYS = {"local": _COMMON | {"command", "weights"}, "endpoint": _COMMON | {"url", "model", "send", "credential_env"}}
SETTINGS_FILE = "providers.json"
DEFAULT = {"profile": "local", "use": {}, "providers": {}}


@dataclass(frozen=True, slots=True)
class Settings:
    profile: str
    use: dict[str, str]
    providers: dict[str, dict]

    def select(self, capability: str) -> Provider:
        """The provider chosen for a capability, ready to use. There is no fallback."""
        if capability not in FIELDS:
            raise ConfigError(f"unknown capability {capability}")
        name = self.use.get(capability)
        if name is None:
            raise Unavailable(f"no provider is selected for {capability}")
        entry = self.providers[name]
        if entry["capability"] != capability:
            raise Incompatible(f"{name} offers {entry['capability']}, not {capability}")
        if entry["type"] == "endpoint":
            if self.profile == "local":
                raise ConfigError(f"{name} would send data to another program, but the profile is local")
            missing = FIELDS[capability] - set(entry["send"])
            if missing:
                raise ConfigError(f"{name} is not allowed to receive: {sorted(missing)}")
            provider: Provider = Endpoint(name, capability, entry["url"], entry["model"], entry["revision"],
                                          entry["send"], entry.get("credential_env"), entry.get("timeout", 60))
        else:
            provider = LocalProcess(name, capability, entry["command"], entry["weights"], entry["revision"],
                                    entry.get("timeout", 120))
        provider.check()
        return provider


def parse_settings(data: object) -> Settings:
    """Refuse anything unknown or incomplete, so that a typing error cannot widen what is allowed."""
    if not isinstance(data, dict) or data.keys() != DEFAULT.keys():
        raise ConfigError(f"expected exactly these settings: {sorted(DEFAULT)}")
    if data["profile"] not in ("local", "custom"):
        raise ConfigError("profile must be local or custom")
    if not isinstance(data["providers"], dict) or not isinstance(data["use"], dict):
        raise ConfigError("use and providers must be objects")
    for name, entry in data["providers"].items():
        if not isinstance(entry, dict) or entry.get("type") not in _KEYS:
            raise ConfigError(f"{name}: type must be local or endpoint")
        required = _KEYS[entry["type"]] - {"timeout", "credential_env"}
        if not required <= entry.keys() <= _KEYS[entry["type"]]:
            raise ConfigError(f"{name}: expected {sorted(required)}")
        timeout = entry.get("timeout", 60)
        if type(timeout) not in (int, float) or not 0 < timeout <= MAX_TIMEOUT:
            raise ConfigError(f"{name}: timeout must be at most {MAX_TIMEOUT} seconds")
        if entry["capability"] not in FIELDS:
            raise ConfigError(f"{name}: unknown capability")
        lists = ["command"] if entry["type"] == "local" else ["send"]
        texts = required - {*lists, "type", "capability"}
        if not all(isinstance(entry[k], str) and entry[k] for k in texts) or not all(
                isinstance(entry[k], list) and entry[k] and all(isinstance(v, str) for v in entry[k]) for k in lists):
            raise ConfigError(f"{name}: a setting has the wrong type")
        if entry["type"] == "endpoint":
            _check_endpoint(name, entry)
    for capability, name in data["use"].items():
        if capability not in FIELDS or name not in data["providers"]:
            raise ConfigError(f"use: {capability} names an unknown capability or provider")
    return Settings(data["profile"], data["use"], data["providers"])


def _check_endpoint(name: str, entry: dict) -> None:
    try:
        url = urlsplit(entry["url"])
        host, _ = url.hostname, url.port
    except ValueError as error:
        raise ConfigError(f"{name}: invalid address") from error
    if url.scheme not in ("http", "https") or not host or "@" in url.netloc or url.query or url.fragment:
        raise ConfigError(f"{name}: the address must be plain http or https, without a login or query")
    if url.scheme == "http" and host not in ("127.0.0.1", "::1", "localhost"):
        raise ConfigError(f"{name}: only this computer may be reached without https")
    if not set(entry["send"]) <= FIELDS[entry["capability"]]:
        raise ConfigError(f"{name}: send lists unknown fields")
    credential = entry.get("credential_env")
    if credential is not None and not (isinstance(credential, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", credential)):
        raise ConfigError(f"{name}: credential_env must be the name of a variable, not the secret itself")


def load_settings(state: str | Path) -> Settings:
    try:
        raw = (Path(state) / SETTINGS_FILE).read_bytes()
    except FileNotFoundError:
        return parse_settings(DEFAULT)
    try:
        return parse_settings(json.loads(raw))
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as error:
        raise ConfigError(f"{SETTINGS_FILE} is not valid JSON") from error


# Using a provider as an analysis stage

def tag_stage(provider: Provider, labels: list[str], every: float = 5.0, most: int = 24) -> Stage:
    """Score evenly spaced pictures of a video. Every setting that affects the answer is part of the key."""
    info = provider.info

    def run(job: StageInput) -> dict:
        length = job.inputs["metadata"]["duration"]
        if not length or not job.inputs["metadata"]["video"]:
            return {"tags": [], "coverage": []}
        count = max(1, min(most, math.ceil(length / every)))
        step = length / count
        frames = tuple(Frame(round((n + 0.5) * step, 3), picture(job.path, (n + 0.5) * step)) for n in range(count))
        result = ask(provider, TagRequest(frames, tuple(labels)))
        # Only single pictures were seen. The time between them was not analysed.
        return {**result, "coverage": [f.time for f in frames]}

    return Stage("tags", "1", run, frozenset({"video"}), {
        "provider": info.name, "revision": info.revision, "identity": info.identity, "labels": sorted(labels),
        "every": every, "most": most}, needs=("metadata",))


def picture(path: str, time: float, width: int = 512) -> bytes:
    """One frame without any metadata from the source file."""
    with picture_input(path) as (opened, upright):
        data = run_tool("ffmpeg", [
            "-nostdin", "-ss", f"{time:.3f}", *opened, "-map", "0:v:0", "-frames:v", "1", "-map_metadata", "-1",
            "-vf", f"{upright}scale='min({width},iw)':-2", "-f", "mjpeg", "-threads", "1", "pipe:1"], timeout=30)
    if not data.startswith(b"\xff\xd8"):
        raise StageError("no picture could be read at the requested time")
    return data
