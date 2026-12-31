"""
API keys are saved encrypted with Windows' data protection (DPAPI): Windows keeps the key that
opens them with the user's account, so a copy of config.json is of no use elsewhere. It doesn't
keep out other programs that run as the same user. On other systems they are saved as they are.
"""
import base64
import ctypes
import os
from functools import lru_cache

PREFIX = "dpapi:"
UNREADABLE = "Your saved key can't be read by this Windows account. Enter it again."

_secrets = set()  # Keys in use, to keep them out of messages.


class LockedKey(Exception):
    """A saved key that was encrypted for another user or computer, or was damaged."""


def available() -> bool:
    return os.name == "nt"


def _dpapi(function: str, data: bytes) -> bytes:
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    buffer = ctypes.create_string_buffer(data, len(data))
    given, result = Blob(len(data), buffer), Blob()
    call = getattr(ctypes.WinDLL("crypt32", use_last_error=True), function)
    # 1: never show a window.
    if not call(ctypes.byref(given), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(result.data)


def is_sealed(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def seal(value):
    """The form in which a key is written. What can't be encrypted stays as it is."""
    if not value or not isinstance(value, str) or is_sealed(value) or not available():
        return value
    remember(value)
    try:
        return PREFIX + base64.b64encode(_dpapi("CryptProtectData", value.encode("utf-8"))).decode("ascii")
    except OSError as error:
        print(f"[settings] A key couldn't be encrypted: {type(error).__name__}")
        return value


@lru_cache(maxsize=64)  # The settings are read very often.
def _open(value: str) -> str:
    try:
        data = base64.b64decode(value[len(PREFIX):], validate=True)
        return _dpapi("CryptUnprotectData", data).decode("utf-8")
    except (OSError, ValueError, AttributeError) as error:
        raise LockedKey(UNREADABLE) from error


def unseal(value):
    """The key behind a saved value. Raises LockedKey if it can't be read."""
    if is_sealed(value):
        value = _open(value)
    if value and isinstance(value, str):
        remember(value)
    return value


def remember(secret: str) -> None:
    if len(secret) >= 8:
        _secrets.add(secret)


def redact(text: str) -> str:
    """Text from elsewhere, such as an error of a provider, with any of our keys taken out."""
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, "[API key]")
    return text
