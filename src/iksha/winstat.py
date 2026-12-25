"""File information on Windows, including the change time that Python leaves out.

Python reports the creation time as st_ctime there. Without the change time, an edit that
restores the modification time cannot be noticed. Import this module on Windows only.
"""

from __future__ import annotations

import ctypes
import msvcrt
import os
from ctypes import wintypes

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateFileW.restype = wintypes.HANDLE
_kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_INVALID = wintypes.HANDLE(-1).value
_READ_ATTRIBUTES, _SHARE_ALL, _OPEN_EXISTING = 0x80, 0x7, 3
_FLAGS = 0x02000000 | 0x00200000  # Allow folders, and open links themselves instead of their targets.
_EPOCH = 116_444_736_000_000_000  # 1970 in 100-nanosecond steps since 1601.


class _BasicInfo(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int64) for name in ("created", "accessed", "written", "changed")] + [
        ("attributes", wintypes.DWORD)]


class Info:
    """A stat result whose st_ctime_ns is the change time, as on other systems. 0 if not recorded."""

    __slots__ = ("_info", "st_ctime_ns")

    def __init__(self, info: os.stat_result, changed: int):
        self._info, self.st_ctime_ns = info, changed

    def __getattr__(self, name: str):
        return getattr(self._info, name)


def _change_time(handle: int) -> int:
    basic = _BasicInfo()
    if not _kernel.GetFileInformationByHandleEx(handle, 0, ctypes.byref(basic), ctypes.sizeof(basic)):
        return 0
    return (basic.changed - _EPOCH) * 100 if basic.changed else 0


def lstat(path: str) -> Info:
    info = os.lstat(path)
    # Asking for attributes only does not conflict with programs that have the file locked.
    handle = _kernel.CreateFileW(path, _READ_ATTRIBUTES, _SHARE_ALL, None, _OPEN_EXISTING, _FLAGS, None)
    if handle in (None, _INVALID):
        return Info(info, 0)
    try:
        return Info(info, _change_time(handle))
    finally:
        _kernel.CloseHandle(handle)


def fstat(descriptor: int) -> Info:
    return Info(os.fstat(descriptor), _change_time(msvcrt.get_osfhandle(descriptor)))
