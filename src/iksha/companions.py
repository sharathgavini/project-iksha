"""Recognise files that belong together, by name and within one folder."""

from __future__ import annotations

import re

from .classify import KIND_BY_EXTENSION

MULTIPART = "multi:"
_INSTA = re.compile(r"(?:vid|lrv|img|pro_vid|pro_lrv)_(\d{8}_\d{6})(?:_\d{2})?_\d{3}")
_GOPRO = re.compile(r"(?:g[hxlp]\d{2}|gopr)(\d{4})")
_CAMERA_SUFFIX = re.compile(r"(.*\d)[mts]\d{2}")  # C0001M01.XML, C0001T01.JPG, C0001S03.MP4
_PROXY = re.compile(r"(.+?)[ _.-]proxy")
# IMG_E1234.HEIC is an edited photo and IMG_O1234.AAE keeps its original settings.
_APPLE_EDIT = re.compile(r"img_[eo](\d+)")


def group_key(name: str) -> str:
    """Files in one folder with the same key are treated as one recording or photo.

    A key that starts with MULTIPART names a format that can span several files, so the
    group can never be assumed to be complete.
    """
    stem, dot, ext = name.casefold().rpartition(".")
    if not dot:
        return name.casefold()
    if KIND_BY_EXTENSION.get(ext) == "sidecar":  # IMG_1.CR3.xmp belongs to IMG_1.CR3
        inner, inner_dot, inner_ext = stem.rpartition(".")
        if inner_dot and inner_ext in KIND_BY_EXTENSION:
            stem = inner
    if match := _INSTA.fullmatch(stem):
        return f"{MULTIPART}insta360:{match[1]}"
    if match := _GOPRO.fullmatch(stem):
        return f"{MULTIPART}gopro:{match[1]}"
    if match := _APPLE_EDIT.fullmatch(stem):
        return f"img_{match[1]}"
    for pattern in (_PROXY, _CAMERA_SUFFIX):
        if match := pattern.fullmatch(stem):
            return match[1]
    return stem
