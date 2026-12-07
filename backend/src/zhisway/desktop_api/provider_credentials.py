"""Protect desktop provider configuration using the Windows account's DPAPI key."""

import ctypes
import sys
from ctypes import wintypes


class _DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(wintypes.BYTE))]


def protect(data: bytes, *, encrypt: bool) -> bytes:
    if sys.platform != "win32":
        raise OSError("仅 Windows 支持加密保存桌面模型供应商。")

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    transform = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    transform.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR if encrypt else ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    transform.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    buffer = (wintypes.BYTE * len(data)).from_buffer_copy(data)
    source = _DataBlob(len(data), buffer)
    result = _DataBlob()
    if not transform(
        ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(result)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel32.LocalFree(ctypes.cast(result.data, wintypes.HLOCAL))
