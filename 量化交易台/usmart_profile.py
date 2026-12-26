"""Locally saved settings for the HK account dialog, protected by user-scoped Windows DPAPI."""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import tempfile


FIELDS = ("channel", "public", "private", "login", "region", "password")


def ledger_scope(fields):
    """Match existing journal rows without sharing credentials with the allocator."""
    keys = [fields.get(k, "") for k in ("channel", "region", "login")]
    return hashlib.sha256(json.dumps(keys).encode()).hexdigest()


class ProfileError(Exception):
    pass


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def profile_path():
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        raise ProfileError("本机加密保存需要 Windows 用户配置目录。")
    return Path(os.environ["LOCALAPPDATA"]) / "KYTradingAgent" / "uSMART-HK" / "profile.dpapi"


def _protect(data, *, decrypt=False):
    if os.name != "nt":
        raise ProfileError("本机加密保存需要 Windows。")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    local_free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    func = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    blob_ptr = ctypes.POINTER(DataBlob)
    func.argtypes = [blob_ptr, ctypes.c_void_p, blob_ptr, ctypes.c_void_p, ctypes.c_void_p,
                     wintypes.DWORD, blob_ptr]
    func.restype = wintypes.BOOL
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = DataBlob(len(buf), buf)
    result = DataBlob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN (1); omit LOCAL_MACHINE so only this user can decrypt.
        if not func(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise ProfileError("Windows 未能加密或解密这份本机资料。")
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(buf, 0, len(buf))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            local_free(result.data)


def load_profile(path=None):
    try:
        data = (path or profile_path()).read_bytes()
    except FileNotFoundError:
        return {}
    except OSError:
        raise ProfileError("无法读取本机保存的资料。") from None
    try:
        record = json.loads(_protect(data, decrypt=True))
        if (not isinstance(record, dict) or record.get("version") != 1
                or not isinstance(record.get("fields"), dict)
                or any(not isinstance(record["fields"].get(k), str) for k in FIELDS)):
            raise ValueError()
        return {k: record["fields"][k] for k in FIELDS}
    except (ValueError, UnicodeError):
        raise ProfileError("本机保存的资料格式无效。") from None


def save_profile(fields, path=None):
    path = path or profile_path()
    selected = {k: fields[k] for k in FIELDS}
    record = json.dumps({"version": 1, "fields": selected}, ensure_ascii=False).encode("utf-8")
    encrypted = _protect(record)
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(encrypted)
        os.replace(temp, path)
    except OSError:
        raise ProfileError("无法写入本机加密资料。") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def forget_profile(path=None):
    try:
        (path or profile_path()).unlink(missing_ok=True)
    except OSError:
        raise ProfileError("无法清除本机保存的资料。") from None
