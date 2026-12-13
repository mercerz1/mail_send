# -*- coding: utf-8 -*-
"""单实例运行保护（跨平台）。

- Windows：命名互斥量（进程退出自动释放）
- macOS/Linux：data/.instance.lock 文件锁（进程退出自动释放）
用于避免重复启动导致端口争用、多个托盘图标、窗口互相干扰。
"""
import ctypes
import os
import sys

MUTEX_NAME = 'Local\\MailSenderTool_SingleInstance_v1'
_handle = None
_lock_file = None
_win32 = None


def _mutex_name(port):
    return '%s_%s' % (MUTEX_NAME, int(port or 5100))


def _app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def acquire(port=5100):
    """尝试获取指定端口的单实例锁；成功返回 True，已有实例返回 False。"""
    global _handle, _lock_file, _win32
    if sys.platform == 'win32':
        try:
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            handle = kernel32.CreateMutexW(None, False, _mutex_name(port))
            error = ctypes.get_last_error()
            if not handle:
                # 无法创建互斥量时不阻止启动，避免极端环境无法运行
                return True
            if error == 183:  # ERROR_ALREADY_EXISTS
                kernel32.CloseHandle(handle)
                return False
            _handle = handle
            _win32 = kernel32
            return True
        except Exception:
            return True
    try:
        import fcntl
        lock_path = os.path.join(_app_dir(), 'data', '.instance_%s.lock' % int(port or 5100))
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        handle = open(lock_path, 'a+')
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        _lock_file = handle
        return True
    except Exception:
        return True


def release():
    """显式释放（正常情况下进程退出时系统自动释放）。"""
    global _handle, _lock_file, _win32
    try:
        if _handle and _win32:
            _win32.CloseHandle(_handle)
    except Exception:
        pass
    _handle = None
    _win32 = None
    try:
        if _lock_file:
            import fcntl
            fcntl.flock(_lock_file.fileno(), fcntl.LOCK_UN)
            _lock_file.close()
    except Exception:
        pass
    _lock_file = None
