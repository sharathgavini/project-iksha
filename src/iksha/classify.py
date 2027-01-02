"""Classification by file name only. It says nothing about the actual format."""

from __future__ import annotations

import os

_KINDS = {
    "photo": "jpg jpeg jpe png gif tif tiff bmp webp heic heif hif avif jxl insp",
    "raw": "3fr arw cr2 cr3 crw dng erf gpr iiq kdc mef mos mrw nef nrw orf pef raf raw rw2 rwl sr2 srf srw x3f",
    "video": "mp4 mov m4v avi mkv webm mts m2ts mpg mpeg wmv 3gp mxf insv 360 osv braw r3d",
    "audio": "wav mp3 aac m4a flac ogg opus aif aiff wma",
    "sidecar": "xmp xml thm lrv lrf srt vtt aae gpx fit cube json pp3 dop",
}
HELPER = "helper"
KIND_BY_EXTENSION = {ext: kind for kind, exts in _KINDS.items() for ext in exts.split()}


def classify(name: str) -> tuple[str, str]:
    """Return (kind, lower-case extension without the dot)."""
    ext = os.path.splitext(name)[1][1:].lower()
    if name.startswith("._"):  # A Mac keeps extra details of IMG_1.JPG in ._IMG_1.JPG. It is not a photo.
        return HELPER, ext
    return KIND_BY_EXTENSION.get(ext, "unknown"), ext
