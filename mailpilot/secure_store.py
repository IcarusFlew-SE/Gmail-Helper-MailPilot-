"""Encrypt the OAuth token at rest with Windows DPAPI (current-user scope).

The refresh token grants gmail.modify on the whole mailbox, so it is never written in plaintext.
DPAPI ties the ciphertext to this Windows user account: a copied file is useless on another account or machine.
"""
import ctypes
import os
import sys
from pathlib import Path

_ENTROPY = b"MailPilot-token-v1"  # domain separation, not a secret
_UI_FORBIDDEN = 0x1

if sys.platform == "win32":
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    for _fn in (_crypt32.CryptProtectData, _crypt32.CryptUnprotectData):
        _fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
        _fn.restype = wintypes.BOOL

    def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
        buf = ctypes.create_string_buffer(data, len(data))  # keep buf alive alongside the blob
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _dpapi(fn, data: bytes) -> bytes:
        (src, _a), (ent, _b), out = _blob(data), _blob(_ENTROPY), _Blob()
        if not fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, _UI_FORBIDDEN, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise OSError("DPAPI token storage requires Windows")
    return _dpapi(_crypt32.CryptProtectData, data)


def unprotect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise OSError("DPAPI token storage requires Windows")
    return _dpapi(_crypt32.CryptUnprotectData, data)


def save_token(path: Path, token_json: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(protect(token_json.encode()))
    os.replace(tmp, path)  # atomic: a crash never leaves a half-written token


def load_token(path: Path) -> str | None:
    """Return the decrypted token JSON, migrating a legacy plaintext token.json next to it."""
    legacy = path.with_name("token.json")
    if legacy.exists():
        save_token(path, legacy.read_text())
        legacy.unlink()
    return unprotect(path.read_bytes()).decode() if path.exists() else None
