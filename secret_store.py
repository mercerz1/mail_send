# -*- coding: utf-8 -*-
"""SMTP 密码落盘保护：优先使用 Windows DPAPI 加密，其他平台保持明文。

- protect(text)   -> 'dpapi:<base64>'（Windows 且 DPAPI 可用），否则原样返回
- unprotect(text) -> 明文；无法解密（换了 Windows 用户/机器）返回空串

DPAPI 由 Windows 按当前登录用户派生密钥，config.json 被复制到别的电脑或
别的 Windows 账户下无法解密，需要重新填写密码。
"""
import base64
import ctypes
import sys
from ctypes import wintypes

PREFIX = 'dpapi:'
ENTROPY = b'mail_sender_smtp_v1'
CRYPTPROTECT_UI_FORBIDDEN = 0x1
IS_WINDOWS = sys.platform == 'win32'


class _DataBlob(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD),
                ('pbData', ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _blob_bytes(blob):
    return ctypes.string_at(blob.pbData, blob.cbData)


def _crypt32():
    lib = ctypes.WinDLL('crypt32', use_last_error=True)
    lib.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    lib.CryptProtectData.restype = wintypes.BOOL
    lib.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DataBlob)]
    lib.CryptUnprotectData.restype = wintypes.BOOL
    return lib


def _local_free(pointer):
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree(pointer)
    except Exception:
        pass


def is_protected(value):
    return str(value or '').startswith(PREFIX)


def protect(text):
    """加密密码；DPAPI 不可用时返回原文（调用方仍按明文写入）。"""
    text = str(text or '')
    if not text or is_protected(text) or not IS_WINDOWS:
        return text
    try:
        crypt32 = _crypt32()
        in_blob, in_buf = _blob(text.encode('utf-8'))
        entropy_blob, entropy_buf = _blob(ENTROPY)
        out_blob = _DataBlob()
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob), 'mail_sender', ctypes.byref(entropy_blob),
            None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
        if not ok:
            return text
        try:
            return PREFIX + base64.b64encode(_blob_bytes(out_blob)).decode('ascii')
        finally:
            _local_free(out_blob.pbData)
    except Exception:
        return text


def unprotect(value):
    """解密；非 dpapi: 前缀按明文原样返回，解密失败返回空串。"""
    text = str(value or '')
    if not text or not is_protected(text):
        return text
    try:
        raw = base64.b64decode(text[len(PREFIX):])
        crypt32 = _crypt32()
        in_blob, in_buf = _blob(raw)
        entropy_blob, entropy_buf = _blob(ENTROPY)
        out_blob = _DataBlob()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, ctypes.byref(entropy_blob),
            None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
        if not ok:
            return ''
        try:
            return _blob_bytes(out_blob).decode('utf-8')
        finally:
            _local_free(out_blob.pbData)
    except Exception:
        return ''
