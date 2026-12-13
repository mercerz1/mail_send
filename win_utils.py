# -*- coding: utf-8 -*-
"""Windows 桌面交互底层工具（ctypes 标准库实现，第三方依赖全部可选）。

只提供能力，不包含发送业务逻辑：
- 用户空闲时长（GetLastInputInfo）
- 顶层窗口枚举、等待、激活
- 按键 / 快捷键发送（keybd_event）
- 剪贴板文本、文件写入（用于粘贴正文与附件）
- Foxmail 可执行文件、数据目录探测
- 进程探测（psutil 可选）
"""
import ctypes
import os
import sys
import time
from ctypes import wintypes

IS_WINDOWS = sys.platform == 'win32'

if IS_WINDOWS:
    try:
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    except Exception:  # pragma: no cover - 仅在极端环境触发
        user32 = kernel32 = shell32 = None
else:
    user32 = kernel32 = shell32 = None


# 显式声明 64 位句柄参数类型，避免 HWND/HANDLE 被按 32 位 int 截断
if IS_WINDOWS and user32 and kernel32:
    try:
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.SetFocus.argtypes = [wintypes.HWND]
        user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetWindow.restype = wintypes.HWND
        user32.GetLastActivePopup.argtypes = [wintypes.HWND]
        user32.GetLastActivePopup.restype = wintypes.HWND
        user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                        wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 空闲检测
# ---------------------------------------------------------------------------
class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.UINT), ('dwTime', wintypes.DWORD)]


def get_idle_seconds():
    """返回当前用户无鼠标/键盘输入的秒数；非 Windows 或失败时返回 0。"""
    if not IS_WINDOWS or not user32 or not kernel32:
        return 0.0
    try:
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return 0.0
        tick = int(kernel32.GetTickCount64())
        # dwTime 为 32 位 tick，按 2^32 取模比较，避免 49.7 天回绕
        now32 = tick & 0xFFFFFFFF
        delta = now32 - int(info.dwTime)
        if delta < 0:
            delta += 0x100000000
        return max(0.0, delta / 1000.0)
    except Exception:
        return 0.0


def is_user_idle(seconds):
    """用户空闲是否已达到或超过 seconds 秒。"""
    return get_idle_seconds() >= float(seconds or 0)


# ---------------------------------------------------------------------------
# 窗口
# ---------------------------------------------------------------------------
def list_windows(title_keyword='', visible_only=True, class_keyword=''):
    """枚举顶层窗口，可按标题/窗口类关键字过滤（忽略大小写）。

    返回 [{hwnd, title, pid, class}]，按标题排序。
    """
    if not IS_WINDOWS or not user32:
        return []
    keyword = str(title_keyword or '').strip().lower()
    class_keyword = str(class_keyword or '').strip().lower()
    result = []

    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, _lparam):
        try:
            if visible_only and not user32.IsWindowVisible(hwnd):
                return True
            length = int(user32.GetWindowTextLengthW(hwnd))
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            # 按类名查找时必须保留无标题窗口（Foxmail 主窗体标题为空）
            if not class_keyword and length <= 0:
                return True
            if keyword and keyword not in title.lower():
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if class_keyword and class_keyword not in cls.value.lower():
                return True
            result.append({'hwnd': int(hwnd), 'title': title,
                           'pid': int(pid.value), 'class': cls.value})
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.EnumWindows(enum_proc(_callback), 0)
    except Exception:
        return []
    result.sort(key=lambda item: item['title'])
    return result


def get_window_info(hwnd):
    """按句柄返回 {hwnd, title, pid, class}；窗口不存在时返回 None。"""
    if not IS_WINDOWS or not user32 or not hwnd:
        return None
    try:
        hwnd = int(hwnd)
        if not user32.IsWindow(hwnd):
            return None
        length = int(user32.GetWindowTextLengthW(hwnd))
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        return {'hwnd': hwnd, 'title': buf.value,
                'pid': int(pid.value), 'class': cls.value}
    except Exception:
        return None


def get_window_rect(hwnd):
    """返回窗口屏幕坐标 (left, top, right, bottom)；失败返回 None。"""
    if not IS_WINDOWS or not user32 or not hwnd:
        return None
    try:
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        rect = wintypes.RECT()
        if not user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
            return None
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        return None


def click_screen_point(x, y, expected_hwnd=None):
    """在屏幕坐标单击左键；传入 expected_hwnd 时要求它仍在前台。"""
    if not IS_WINDOWS or not user32:
        return False
    try:
        if expected_hwnd is not None and not is_window_foreground(int(expected_hwnd)):
            return False
        user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        user32.SetCursorPos.restype = wintypes.BOOL
        if not user32.SetCursorPos(int(x), int(y)):
            return False
        time.sleep(0.08)
        if expected_hwnd is not None and not is_window_foreground(int(expected_hwnd)):
            return False
        user32.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
        time.sleep(0.05)
        user32.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP
        return True
    except Exception:
        return False


def find_window(title_keyword, visible_only=True):
    """返回第一个标题包含关键字的可见窗口，找不到返回 None。"""
    windows = list_windows(title_keyword, visible_only=visible_only)
    return windows[0] if windows else None


def wait_for_window(title_keyword, timeout=10.0, interval=0.4):
    """在 timeout 秒内等待窗口出现。"""
    deadline = time.time() + max(0.0, float(timeout or 0))
    while time.time() <= deadline:
        window = find_window(title_keyword)
        if window:
            return window
        time.sleep(interval)
    return None


def find_window_by_class(class_keyword, visible_only=True):
    """返回第一个窗口类名包含关键字的顶层窗口，找不到返回 None。"""
    windows = list_windows('', visible_only=visible_only, class_keyword=class_keyword)
    return windows[0] if windows else None


def wait_for_window_by_class(class_keyword, timeout=10.0, interval=0.3):
    """在 timeout 秒内等待指定窗口类出现。"""
    deadline = time.time() + max(0.0, float(timeout or 0))
    while time.time() <= deadline:
        window = find_window_by_class(class_keyword)
        if window:
            return window
        time.sleep(interval)
    return None


def find_foxmail_window_by_class(class_keyword, visible_only=False):
    """按窗体类查找 Foxmail 窗口，并要求所属进程为 Foxmail.exe。"""
    windows = list_foxmail_windows('', visible_only=visible_only, class_keyword=class_keyword)
    return windows[0] if windows else None


def wait_for_foxmail_window_by_class(class_keyword, timeout=10.0, interval=0.3):
    """在 timeout 秒内等待属于 Foxmail.exe 的指定窗体类出现。"""
    deadline = time.time() + max(0.0, float(timeout or 0))
    while time.time() <= deadline:
        window = find_foxmail_window_by_class(class_keyword)
        if window:
            return window
        time.sleep(interval)
    return None


def find_foxmail_main_window(title_keyword='Foxmail'):
    """定位 Foxmail 主窗口：窗体类 + 进程身份双重校验。

    只用标题匹配会把“企业微信里名为 Foxmail 的聊天窗口”或资源管理器
    误当成 Foxmail，随后把按键发进企业微信，触发其全局搜索。因此这里
    要求窗口所属进程必须是 Foxmail.exe。
    """
    # 1) 可见的 TFoxMainFrm 主界面
    for window in list_foxmail_windows('', class_keyword='TFoxMainFrm'):
        return window
    # 2) 隐藏的 TFoxMainFrm（主界面可能被最小化到托盘）
    for window in list_foxmail_windows('', visible_only=False, class_keyword='TFoxMainFrm'):
        return window
    # 3) Delphi 启动器壳 TApplication，必须同时匹配标题
    for window in list_foxmail_windows(title_keyword, class_keyword='TApplication'):
        return window
    # 4) 兜底：仍必须确认进程是 Foxmail，排除资源管理器同名目录
    for window in list_foxmail_windows(title_keyword):
        title = str(window.get('title') or '')
        if '资源管理器' in title or 'Explorer' in title:
            continue
        return window
    return None


def wait_for_foxmail_main_window(title_keyword='Foxmail', timeout=10.0, interval=0.3):
    """等待 Foxmail 主窗口出现（进程身份校验）。"""
    deadline = time.time() + max(0.0, float(timeout or 0))
    while time.time() <= deadline:
        window = find_foxmail_main_window(title_keyword)
        if window:
            return window
        time.sleep(interval)
    return None


GW_OWNER = 4


def _window_pid(hwnd):
    """返回窗口所属进程 PID，失败返回 0。"""
    if not IS_WINDOWS or not user32 or not hwnd:
        return 0
    try:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def get_process_exe(pid):
    """查询进程完整路径；失败返回空字符串（权限不足/进程已退出）。"""
    if not IS_WINDOWS or not kernel32 or not pid:
        return ''
    handle = None
    try:
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ''
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
    except Exception:
        return ''
    finally:
        if handle:
            try:
                kernel32.CloseHandle(handle)
            except Exception:
                pass
    return ''


def get_window_process(hwnd):
    """返回窗口所属进程信息：{pid, exe, name}。"""
    pid = _window_pid(hwnd)
    exe = get_process_exe(pid)
    return {'pid': pid, 'exe': exe, 'name': os.path.basename(exe) if exe else ''}


def is_foxmail_process(info):
    """判断进程信息是否属于 Foxmail；进程身份无法确认时返回 False。"""
    if isinstance(info, dict):
        exe = str(info.get('exe') or '')
        name = str(info.get('name') or os.path.basename(exe))
    else:
        exe = str(info or '')
        name = os.path.basename(exe)
    text = (name + ' ' + exe).lower()
    return 'foxmail' in text


def is_foxmail_window(window):
    """窗口是否真的属于 Foxmail.exe（不是仅标题含 Foxmail）。"""
    if not window:
        return False
    return is_foxmail_process(get_window_process(window.get('hwnd')))


def list_foxmail_windows(title_keyword='', visible_only=True, class_keyword=''):
    """枚举 Foxmail 进程的顶层窗口，按标题/窗体类过滤。"""
    return [window for window in list_windows(title_keyword, visible_only=visible_only,
                                              class_keyword=class_keyword)
            if is_foxmail_window(window)]


def get_foreground_info():
    """返回当前前台窗口信息；无前台窗口返回 None。"""
    if not IS_WINDOWS or not user32:
        return None
    try:
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return None
        length = int(user32.GetWindowTextLengthW(hwnd))
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        info = get_window_process(hwnd)
        info.update({'hwnd': hwnd, 'title': buf.value, 'class': cls.value})
        return info
    except Exception:
        return None


def describe_foreground():
    """前台窗口的可读描述，用于日志与错误提示。"""
    info = get_foreground_info()
    if not info:
        return '无前台窗口'
    name = info.get('name') or info.get('exe') or '未知进程'
    title = info.get('title') or info.get('class') or '无标题'
    return '%s（%s，pid=%s，窗口：%s）' % (name, info.get('exe') or '路径未知',
                                          info.get('pid'), title)


def is_foreground_foxmail(hwnd=None):
    """前台窗口是否属于 Foxmail；指定 hwnd 时还必须与它同一进程。"""
    info = get_foreground_info()
    if not info or not is_foxmail_process(info):
        return False
    if hwnd is not None:
        if int(info.get('pid') or 0) != _window_pid(hwnd):
            return False
    return True


def _window_owner(hwnd):
    """返回窗口的属主窗口（GW_OWNER），无属主返回 0。"""
    try:
        return int(user32.GetWindow(int(hwnd), GW_OWNER) or 0)
    except Exception:
        return 0


def _is_owned_by(candidate, target, depth=8):
    """candidate 是否为 target 本身，或由 target 直接/间接拥有的窗口。"""
    candidate = int(candidate or 0)
    target = int(target or 0)
    if not candidate or not target:
        return False
    for _ in range(depth):
        if candidate == target:
            return True
        candidate = _window_owner(candidate)
        if not candidate:
            return False
    return False


def is_window_foreground(hwnd):
    """判断目标窗口（或它拥有的主窗体/弹窗）当前是否处于前台。

    部分客户端（如 Foxmail 的 TApplication → TFoxMainFrm）激活后，
    GetForegroundWindow 返回的是被拥有的主窗体而不是枚举到的窗口句柄，
    因此不能只比较句柄是否完全相等。
    """
    if not IS_WINDOWS or not user32 or not hwnd:
        return False
    try:
        foreground = int(user32.GetForegroundWindow() or 0)
        if not foreground:
            return False
        if _is_owned_by(foreground, hwnd) or _is_owned_by(hwnd, foreground):
            return True
        popup = int(user32.GetLastActivePopup(int(hwnd)) or 0)
        return bool(popup and (_is_owned_by(foreground, popup)
                               or _is_owned_by(popup, foreground)))
    except Exception:
        return False


def _effective_window(hwnd):
    """优先使用最近活动的、可见的属主/弹窗窗口（如 Foxmail 的主窗体）。"""
    try:
        popup = int(user32.GetLastActivePopup(int(hwnd)) or 0)
        if popup and popup != int(hwnd) and user32.IsWindowVisible(popup):
            return popup
    except Exception:
        pass
    return int(hwnd)


def show_window(hwnd):
    """确保窗口可见：最小化则还原，隐藏则显示。返回是否已可见。"""
    if not IS_WINDOWS or not user32 or not hwnd:
        return False
    try:
        hwnd = int(hwnd)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        elif not user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
        return bool(user32.IsWindowVisible(hwnd))
    except Exception:
        return False


def close_window(hwnd, wait_seconds=2.0):
    """向窗口投递 WM_CLOSE（只关闭窗口，不结束进程），返回窗口是否已消失。"""
    if not IS_WINDOWS or not user32 or not hwnd:
        return False
    try:
        hwnd = int(hwnd)
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        deadline = time.time() + max(0.0, float(wait_seconds or 0))
        while time.time() <= deadline:
            if not user32.IsWindow(hwnd):
                return True
            time.sleep(0.1)
        return not bool(user32.IsWindow(hwnd))
    except Exception:
        return False


def activate_window(hwnd):
    """尝试把窗口置前并恢复显示；返回是否已处于前台。

    使用 AttachThreadInput + Alt 键解锁 + 多次重试，尽量绕过
    Windows 前台焦点锁定（SetForegroundWindow 拒绝切换）。
    激活成功按“前台窗口属于目标窗口”判定，兼容主窗体与启动器
    句柄不同的客户端（如 Foxmail）。
    """
    if not IS_WINDOWS or not user32 or not hwnd:
        return False
    hwnd = int(hwnd)
    try:
        if is_window_foreground(hwnd):
            return True
        target = _effective_window(hwnd)
        for _ in range(3):
            current_tid = int(kernel32.GetCurrentThreadId())
            foreground = user32.GetForegroundWindow()
            foreground_tid = int(user32.GetWindowThreadProcessId(foreground, None)) if foreground else 0
            target_tid = int(user32.GetWindowThreadProcessId(target, None))
            attached = []
            try:
                if foreground_tid and foreground_tid != current_tid:
                    if user32.AttachThreadInput(current_tid, foreground_tid, True):
                        attached.append(foreground_tid)
                if target_tid and target_tid != current_tid and target_tid != foreground_tid:
                    if user32.AttachThreadInput(current_tid, target_tid, True):
                        attached.append(target_tid)

                if user32.IsIconic(target):
                    user32.ShowWindow(target, 9)  # SW_RESTORE
                else:
                    user32.ShowWindow(target, 5)  # SW_SHOW
                user32.BringWindowToTop(target)
                # 先直接切换；失败才用 Alt 解锁。Alt 必须保证释放，
                # 否则会残留修饰键，把后续 F4/字母键组合成企业微信等
                # 第三方程序的全局快捷键。且仅当前台仍是 Foxmail 时才
                # 注入 Alt——前台若是其他程序，这一下会直接落入该程序
                # 并可能打开其菜单/搜索，必须避免。
                switched = bool(user32.SetForegroundWindow(target))
                if not switched and foreground and is_foxmail_process(get_window_process(foreground)):
                    user32.keybd_event(0x12, 0, 0, 0)  # Alt down
                    try:
                        switched = bool(user32.SetForegroundWindow(target))
                    finally:
                        user32.keybd_event(0x12, 0, _KEYEVENTF_KEYUP, 0)  # Alt up
                        time.sleep(0.05)
                user32.SetFocus(target)
            finally:
                for tid in attached:
                    user32.AttachThreadInput(current_tid, tid, False)
            time.sleep(0.3)
            if is_window_foreground(hwnd):
                return True
        return False
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 按键
# ---------------------------------------------------------------------------
_KEYEVENTF_KEYUP = 0x0002

VK_CODES = {
    'CTRL': 0x11, 'CONTROL': 0x11, 'ALT': 0x12, 'SHIFT': 0x10, 'WIN': 0x5B,
    'ENTER': 0x0D, 'RETURN': 0x0D, 'TAB': 0x09, 'ESC': 0x1B, 'ESCAPE': 0x1B,
    'SPACE': 0x20, 'BACKSPACE': 0x08, 'DELETE': 0x2E, 'INSERT': 0x2D,
    'HOME': 0x24, 'END': 0x23, 'PAGEUP': 0x21, 'PAGEDOWN': 0x22,
    'UP': 0x26, 'DOWN': 0x28, 'LEFT': 0x25, 'RIGHT': 0x27,
    'A': 0x41, 'C': 0x43, 'V': 0x56, 'X': 0x58, 'Z': 0x5A, 'S': 0x53,
    'F': 0x46, 'N': 0x4E, 'P': 0x50, 'W': 0x57, 'O': 0x4F, 'R': 0x52,
}
for _index in range(1, 13):
    VK_CODES['F%d' % _index] = 0x6F + _index  # F1=0x70 ... F12=0x7B


def parse_hotkey(spec):
    """把 'ctrl+enter'、'F4' 解析为虚拟键码列表；无法识别返回空列表。

    'none' / 空字符串表示不发送按键。
    """
    text = str(spec or '').strip()
    if not text or text.lower() == 'none':
        return []
    keys = []
    for part in text.replace(' ', '').split('+'):
        if not part:
            continue
        code = VK_CODES.get(part.upper())
        if code is None:
            return []
        keys.append(code)
    return keys


def send_keys(keys, hold_ms=40):
    """按下并释放一组虚拟键（按顺序按下、逆序释放）。返回是否成功。"""
    if not IS_WINDOWS or not user32:
        return False
    keys = [int(k) for k in (keys or [])]
    if not keys:
        return False
    try:
        for code in keys:
            user32.keybd_event(code, 0, 0, 0)
        time.sleep(max(10, int(hold_ms)) / 1000.0)
        for code in reversed(keys):
            user32.keybd_event(code, 0, _KEYEVENTF_KEYUP, 0)
        return True
    except Exception:
        return False


def send_hotkey(spec, hold_ms=40):
    """发送字符串描述的快捷键，如 'ctrl+enter'、'F4'。"""
    return send_keys(parse_hotkey(spec), hold_ms=hold_ms)


def send_hotkey_to_window(title_keyword, spec, wait_seconds=5.0, delay_ms=350):
    """兼容旧接口：统一走 Foxmail 进程校验版本，标题不再作为身份依据。"""
    return send_hotkey_to_foxmail(spec, wait_seconds=wait_seconds,
                                  delay_ms=delay_ms, title_keyword=title_keyword)


def foxmail_foreground_error(hwnd=None):
    """检查前台是否可安全发送按键；可发送返回空字符串，否则返回原因。"""
    info = get_foreground_info()
    if not info:
        return '当前没有前台窗口，已取消按键'
    if not is_foxmail_process(info):
        return '当前前台是 %s，不是 Foxmail，已取消按键（避免触发其他程序快捷键）' % describe_foreground()
    if hwnd is not None:
        if int(info.get('pid') or 0) != _window_pid(hwnd):
            return '当前前台是 Foxmail 的其他窗口（%s），目标窗口不在前台，已取消按键' % describe_foreground()
        if not is_window_foreground(hwnd):
            return 'Foxmail 目标窗口不在前台，已取消按键'
    return ''


def send_hotkey_if_foreground(hwnd, spec, hold_ms=40):
    """仅当前台确实是目标 Foxmail 窗口时才发送快捷键。"""
    hwnd = int(hwnd or 0)
    if not hwnd or not is_foxmail_window({'hwnd': hwnd}):
        return False
    if foxmail_foreground_error(hwnd):
        return False
    return send_hotkey(spec, hold_ms=hold_ms)


def send_hotkey_to_foxmail(spec, wait_seconds=5.0, delay_ms=350, title_keyword='Foxmail'):
    """查找 Foxmail 主窗口、激活并确认前台进程后再发送按键。

    与 send_hotkey_to_window 的区别：窗口身份按 Foxmail.exe 进程校验，
    且发送前再次确认前台进程是 Foxmail。任何一步不满足都取消发送，
    避免按键落入企业微信等第三方程序并触发其全局快捷键。
    """
    keys = parse_hotkey(spec)
    base = {'success': False, 'window': None, 'keys': keys,
            'foreground': describe_foreground()}
    if not keys:
        base['message'] = '快捷键无效或已禁用：%s' % (spec or '空')
        return base
    window = wait_for_foxmail_main_window(title_keyword, timeout=wait_seconds)
    if not window:
        base['message'] = '未找到 Foxmail 主窗口（按窗体类 + Foxmail.exe 进程校验），请先启动并登录 Foxmail'
        return base
    base['window'] = window
    show_window(window['hwnd'])
    activated = activate_window(window['hwnd'])
    if not activated:
        time.sleep(0.25)
        activated = activate_window(window['hwnd'])
    error = foxmail_foreground_error(window['hwnd'])
    if not activated or error:
        base['activated'] = bool(activated)
        base['foreground'] = describe_foreground()
        base['message'] = error or '无法将 Foxmail 窗口切换到前台，已取消按键'
        base['hint'] = '请先手动点击 Foxmail 窗口再重试；若 Foxmail 以管理员运行，请同样以管理员运行本工具'
        return base
    time.sleep(max(0, int(delay_ms)) / 1000.0)
    error = foxmail_foreground_error(window['hwnd'])
    if error:
        activated = activate_window(window['hwnd'])
        if not activated:
            base['activated'] = False
            base['foreground'] = describe_foreground()
            base['message'] = '窗口激活后焦点被其他程序抢走（%s），已取消按键' % base['foreground']
            base['hint'] = '请保持 Foxmail 窗口在前台后重试'
            return base
        error = foxmail_foreground_error(window['hwnd'])
        if error:
            base['activated'] = True
            base['foreground'] = describe_foreground()
            base['message'] = error
            base['hint'] = '请保持 Foxmail 窗口在前台后重试'
            return base
    sent = send_keys(keys)
    base['activated'] = True
    base['foreground'] = describe_foreground()
    base['success'] = bool(sent)
    base['message'] = ('已向 Foxmail 发送按键 %s' % spec) if sent else '按键发送失败'
    return base


# ---------------------------------------------------------------------------
# 剪贴板
# ---------------------------------------------------------------------------
_CF_UNICODETEXT = 13
_CF_HDROP = 15
_GMEM_MOVEABLE = 0x0002


class _DROPFILES(ctypes.Structure):
    _fields_ = [('pFiles', wintypes.DWORD), ('pt', wintypes.POINT),
                ('fNC', wintypes.BOOL), ('fWide', wintypes.BOOL)]


def _open_clipboard():
    for _ in range(10):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def _set_clipboard_data(fmt, data):
    if not IS_WINDOWS or not user32 or not kernel32:
        return False
    try:
        handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            return False
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not _open_clipboard():
            kernel32.GlobalFree(handle)
            return False
        try:
            user32.EmptyClipboard()
            user32.SetClipboardData(fmt, handle)
        finally:
            user32.CloseClipboard()
        return True
    except Exception:
        return False


def set_clipboard_text(text):
    """把文本写入剪贴板（UTF-16LE）。"""
    if not IS_WINDOWS:
        return False
    raw = (str(text or '')).encode('utf-16-le') + b'\x00\x00'
    return _set_clipboard_data(_CF_UNICODETEXT, raw)


def _build_cf_html(html, plain_text=''):
    """构造 Windows CF_HTML（HTML Format）字节负载，偏移按 UTF-8 字节计算。"""
    fragment = str(html or '')
    plain_text = str(plain_text or '')
    header_template = (
        'Version:0.9\r\n'
        'StartHTML:{:010d}\r\n'
        'EndHTML:{:010d}\r\n'
        'StartFragment:{:010d}\r\n'
        'EndFragment:{:010d}\r\n'
    )
    prefix = '<html><body>\r\n<!--StartFragment-->'
    suffix = '<!--EndFragment-->\r\n</body></html>'
    header_len = len(header_template.format(0, 0, 0, 0).encode('ascii'))
    start_html = header_len
    start_fragment = start_html + len(prefix.encode('utf-8'))
    end_fragment = start_fragment + len(fragment.encode('utf-8'))
    end_html = end_fragment + len(suffix.encode('utf-8'))
    header = header_template.format(start_html, end_html, start_fragment, end_fragment)
    return (header + prefix + fragment + suffix).encode('utf-8')


def set_clipboard_html(html, plain_text=''):
    """同时写入 HTML Format 与 CF_UNICODETEXT，便于 Foxmail 粘贴富文本。"""
    if not IS_WINDOWS or not user32 or not kernel32:
        return False
    try:
        user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterClipboardFormatW.restype = wintypes.UINT
    except Exception:
        pass

    def _allocate(data):
        handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            return None
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(handle)
        return handle

    handles = []
    transferred = set()
    try:
        html_format = user32.RegisterClipboardFormatW('HTML Format')
        if not html_format:
            return False
        payloads = [
            (html_format, _build_cf_html(html, plain_text)),
            (_CF_UNICODETEXT, (str(plain_text or '')).encode('utf-16-le') + b'\x00\x00'),
        ]
        for fmt, data in payloads:
            handle = _allocate(data)
            if not handle:
                for _, allocated in handles:
                    kernel32.GlobalFree(allocated)
                return False
            handles.append((fmt, handle))
        if not _open_clipboard():
            for _, allocated in handles:
                kernel32.GlobalFree(allocated)
            return False
        try:
            user32.EmptyClipboard()
            for index, (fmt, handle) in enumerate(handles):
                if not user32.SetClipboardData(fmt, handle):
                    raise OSError('SetClipboardData failed')
                transferred.add(index)
        finally:
            user32.CloseClipboard()
        return True
    except Exception:
        try:
            for index, (_, allocated) in enumerate(handles):
                if index not in transferred:
                    kernel32.GlobalFree(allocated)
        except Exception:
            pass
        return False


def set_clipboard_files(paths):
    """把文件路径列表写入剪贴板（CF_HDROP），用于在邮件正文中粘贴附件。"""
    if not IS_WINDOWS:
        return False
    files = [os.path.abspath(p) for p in (paths or []) if p and os.path.exists(p)]
    if not files:
        return False
    payload = ('\x00'.join(files) + '\x00\x00').encode('utf-16-le')
    header = _DROPFILES()
    header.pFiles = ctypes.sizeof(_DROPFILES)
    header.fWide = True
    raw = bytes(header) + payload
    return _set_clipboard_data(_CF_HDROP, raw)


def get_clipboard_text():
    """读取剪贴板文本，失败返回空字符串。"""
    if not IS_WINDOWS or not user32 or not kernel32:
        return ''
    try:
        if not _open_clipboard():
            return ''
        try:
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return ''
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ''
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return ''


# ---------------------------------------------------------------------------
# 进程 / Foxmail 探测
# ---------------------------------------------------------------------------
def find_processes(name_keyword='foxmail'):
    """按进程名关键字查找进程，psutil 不可用时返回空列表。"""
    keyword = str(name_keyword or '').lower()
    try:
        import psutil
    except Exception:
        return []
    found = []
    try:
        for proc in psutil.process_iter(['pid', 'name', 'exe']):
            try:
                name = proc.info.get('name') or ''
                if keyword and keyword not in name.lower():
                    continue
                found.append({'pid': proc.info.get('pid'), 'name': name,
                              'exe': proc.info.get('exe') or ''})
            except Exception:
                continue
    except Exception:
        return []
    return found


def _foxmail_exe_candidates():
    yield ''
    program_files = os.environ.get('ProgramFiles', r'C:\Program Files')
    program_files_x86 = os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')
    local_appdata = os.environ.get('LOCALAPPDATA', '')
    appdata = os.environ.get('APPDATA', '')
    sub_dirs = ['Foxmail 7.2', 'Foxmail 7.1', 'Foxmail 7.0', 'Foxmail',
                os.path.join('Tencent', 'Foxmail')]
    for base in (program_files, program_files_x86, local_appdata, appdata):
        if not base:
            continue
        for sub in sub_dirs:
            yield os.path.join(base, sub, 'Foxmail.exe')
    try:
        import winreg
        keys = [
            (winreg.HKEY_CURRENT_USER,
             r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Foxmail.exe'),
            (winreg.HKEY_LOCAL_MACHINE,
             r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Foxmail.exe'),
            (winreg.HKEY_LOCAL_MACHINE,
             r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\Foxmail.exe'),
        ]
        for hive, sub in keys:
            try:
                with winreg.OpenKey(hive, sub) as key:
                    value = winreg.QueryValue(key, None)
                    if value:
                        yield str(value).strip('"')
            except Exception:
                continue
    except Exception:
        pass


def find_foxmail_exe(hint=''):
    """探测 Foxmail.exe：优先使用指定路径，其次注册表/常见安装目录/运行进程。"""
    hint = str(hint or '').strip().strip('"')
    if hint and os.path.isfile(hint):
        return hint
    for candidate in _foxmail_exe_candidates():
        if candidate and os.path.isfile(candidate):
            return candidate
    for proc in find_processes('foxmail'):
        exe = proc.get('exe') or ''
        if exe and os.path.isfile(exe):
            return exe
    return ''


def _scan_for_outbox(root, max_depth=4):
    """在 root 下有限深度查找 Foxmail 数据特征（out.box/out.indx 与发件箱目录）。"""
    hits = {'out_box': [], 'outbox_dirs': []}
    root = os.path.abspath(root)
    root_depth = root.rstrip(os.sep).count(os.sep)
    try:
        for current, dirs, files in os.walk(root):
            depth = current.rstrip(os.sep).count(os.sep) - root_depth
            if depth > max_depth:
                dirs[:] = []
                continue
            lower_files = {name.lower() for name in files}
            if 'out.box' in lower_files or 'out.indx' in lower_files:
                hits['out_box'].append(current)
            for name in dirs:
                if name.lower() in ('outbox', '发件箱', 'unsent', 'out'):
                    hits['outbox_dirs'].append(os.path.join(current, name))
    except Exception:
        pass
    return hits


def find_foxmail_data_dirs():
    """探测 Foxmail 数据目录，并标记是否为私有存储格式（out.box/out.indx）。"""
    candidates = []
    home = os.path.expanduser('~')
    for base in (
        os.path.join(home, 'Documents', 'Foxmail'),
        os.path.join(home, 'Documents', 'Foxmail 7.2'),
        os.path.join(os.environ.get('APPDATA', ''), 'Foxmail'),
        os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Foxmail'),
        os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'Foxmail 7.2', 'Storage'),
        os.path.join(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'), 'Foxmail', 'Storage'),
    ):
        if base and os.path.isdir(base):
            candidates.append(base)
    exe = find_foxmail_exe()
    if exe:
        for sub in ('Storage', 'Data'):
            candidate = os.path.join(os.path.dirname(exe), sub)
            if os.path.isdir(candidate):
                candidates.append(candidate)

    result = []
    seen = set()
    for path in candidates:
        real = os.path.abspath(path)
        if real in seen:
            continue
        seen.add(real)
        hits = _scan_for_outbox(real)
        result.append({
            'path': real,
            'has_proprietary_outbox': bool(hits['out_box']),
            'outbox_dirs': hits['outbox_dirs'][:20],
            'out_box_dirs': hits['out_box'][:20],
        })
    return result


def is_admin():
    """当前进程是否以管理员权限运行。"""
    if not IS_WINDOWS or not shell32:
        return False
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False
