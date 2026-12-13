# -*- coding: utf-8 -*-
"""路径二：Foxmail GUI 自动化（空闲保护 + UIA 精确填写）。

说明：
- 本路径不需要 SMTP 授权码，由 Foxmail 使用其已登录账号发信；
- 主窗口按 TFoxMainFrm 窗体类定位，撰写窗口按 TFoxComposeForm 确认存在后才继续；
- 优先用 UIA 点击“写邮件”并定位收件人/主题/正文，附件走“附件”菜单的文件对话框；
- 找不到撰写窗口、附件校验失败或发送后窗口未关闭时均返回失败，避免静默误发；
- 首次在目标机使用请先“预检 + 试运行（dry_run）”，必要时用“控件探测”核对控件。
"""
import importlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, time as dtime

import win_utils


def _path2_config(config):
    config = config or {}
    cfg = dict(((config.get('paths') or {}).get('path2') or {}))
    # 收件人完整信息是主路径与路径二共用的全局设置，跟随主页面；
    # 旧配置仍可只写 paths.path2.fill_full_info。
    if 'fill_full_info' in config:
        cfg['fill_full_info'] = bool(config.get('fill_full_info'))
    return cfg


# ---------------------------------------------------------------------------
# 单 STA 工作线程
# ---------------------------------------------------------------------------
# Flask 每个请求跑在不同线程；pywinauto/UIA 依赖 COM 单元，在未初始化 COM 的
# 线程上枚举控件可能长时间阻塞（实测 Desktop.windows() 可挂起 >120s），这解释了
# “首次能打开撰写窗口、后续完全唤不起”的线程级差异。这里把全部 UIA 操作固定到
# 一个显式 STA 初始化、串行执行的后台线程，并在超时后隔离旧线程重建工作线程。
_WORKER_LOCK = threading.Lock()
_WORKER = {'queue': None, 'thread': None, 'quarantined': False}
_RUN_LOCK = threading.Lock()
_OWNED_COMPOSES = set()
# hwnd -> {pid, title, class, created_at}；随程序重启保留，用于清理上次残留
_OWNED_META = {}
_OWNED_LOADED = False


def _worker_loop(task_queue):
    """工作线程主体：固定 STA，串行执行任务；任务异常只影响本次结果。"""
    try:
        import comtypes
        try:
            comtypes.CoInitializeEx(0)  # COINIT_APARTMENTTHREADED
        except Exception:
            pass
    except Exception:
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
    while True:
        task = task_queue.get()
        if task is None:
            return
        box, draft, config, force, dry_run = task
        try:
            box['result'] = _run_impl(draft, config, force=force, dry_run=dry_run)
        except BaseException as exc:
            box['result'] = {
                'success': False, 'path': 'path2', 'dry_run': bool(dry_run),
                'message': '自动化执行异常：%s' % exc,
                'detail': traceback.format_exc(limit=6),
            }
        finally:
            box['done'].set()


def _ensure_worker():
    """返回当前可用的工作线程（必要时创建新线程和新队列）。"""
    with _WORKER_LOCK:
        thread = _WORKER.get('thread')
        if (thread is not None and thread.is_alive()
                and not _WORKER.get('quarantined')):
            return _WORKER
        task_queue = queue.Queue()
        thread = threading.Thread(target=_worker_loop, args=(task_queue,),
                                  name='path2-uia-worker', daemon=True)
        thread.start()
        _WORKER.update({'queue': task_queue, 'thread': thread, 'quarantined': False})
        return _WORKER


def _quarantine_worker(worker):
    """超时后隔离旧工作线程：不再向它派发任务，后续请求使用新线程。"""
    with _WORKER_LOCK:
        if _WORKER.get('thread') is worker.get('thread'):
            _WORKER['quarantined'] = True


def run_timeout_seconds(config):
    cfg = _path2_config(config)
    try:
        return max(30.0, float(cfg.get('run_timeout') or 180))
    except Exception:
        return 180.0


def _check(name, status, detail, hint=''):
    return {'name': name, 'status': status, 'detail': detail, 'hint': hint}


def _module_available(name):
    try:
        importlib.import_module(name)
        return True
    except Exception:
        return False


def _parse_hhmm(value):
    try:
        hour, minute = str(value or '').strip().split(':')
        return int(hour), int(minute)
    except Exception:
        return None


def in_time_window(start, end, now=None):
    """判断当前时间是否在 [start, end) 内；支持跨零点；配置为空/非法时视为全天。"""
    start_hm = _parse_hhmm(start)
    end_hm = _parse_hhmm(end)
    if not start_hm or not end_hm:
        return True
    current = now or datetime.now().time()
    begin = dtime(hour=start_hm[0], minute=start_hm[1])
    finish = dtime(hour=end_hm[0], minute=end_hm[1])
    if begin == finish:
        return True
    if begin < finish:
        return begin <= current < finish
    return current >= begin or current < finish


def evaluate_gate(config, now=None):
    """空闲/时间窗闸门；返回 {allowed, idle_seconds, required_seconds, in_window, reasons}。"""
    cfg = _path2_config(config)
    idle_seconds = win_utils.get_idle_seconds()
    required = max(0.0, float(cfg.get('idle_minutes') or 0) * 60.0)
    idle_ok = (not cfg.get('require_idle', True)) or idle_seconds >= required
    in_window = in_time_window(cfg.get('window_start'), cfg.get('window_end'), now)
    reasons = []
    if not idle_ok:
        reasons.append('用户空闲 %.1f 分钟，未达到要求的 %.1f 分钟' %
                       (idle_seconds / 60.0, required / 60.0))
    if not in_window:
        reasons.append('当前时间不在允许窗口 %s-%s 内' %
                       (cfg.get('window_start'), cfg.get('window_end')))
    return {
        'allowed': idle_ok and in_window,
        'idle_seconds': round(idle_seconds, 1),
        'required_seconds': required,
        'idle_ok': idle_ok,
        'in_window': in_window,
        'window_start': cfg.get('window_start') or '',
        'window_end': cfg.get('window_end') or '',
        'reasons': reasons,
    }


COMPOSE_CLASS = 'TFoxComposeForm'
SUBJECT_PANEL = 'pnlSubject'
BODY_AUTOMATION_ID = 'fox_html_content_textarea'
BODY_AUTOMATION_IDS = (BODY_AUTOMATION_ID,)
# 正文编辑器若由内嵌浏览器承载，UIA 可能只暴露这些窗口类；作为定位/点击兜底
BODY_CLASS_HINTS = ('Internet Explorer_Server', 'Chrome_RenderWidgetHostHWND')
BODY_MIN_WIDTH = 240
BODY_MIN_HEIGHT = 120
DEFAULT_COMPOSE_TITLES = ['写邮件', '新邮件', 'Compose']


def _find_compose_window(cfg):
    """定位已打开的撰写窗口：优先按 Foxmail 窗体类，标题仅作兜底。

    标题兜底同样要求窗口属于 Foxmail.exe，避免把企业微信里标题含
    “写邮件”的窗口当成撰写窗口。
    """
    for window in win_utils.list_foxmail_windows('', class_keyword=COMPOSE_CLASS):
        return window
    titles = [part.strip() for part in str(cfg.get('compose_title') or '').split('|') if part.strip()]
    if not titles:
        titles = DEFAULT_COMPOSE_TITLES
    for keyword in titles:
        for window in win_utils.list_foxmail_windows(keyword):
            return window
    return None


def _list_composes(visible_only=True):
    return win_utils.list_foxmail_windows('', visible_only=visible_only,
                                          class_keyword=COMPOSE_CLASS)


def _owned_store_path():
    """撰写窗口归属文件，放在程序目录 logs 下，随程序重启保留。"""
    base = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)
            else os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, 'logs', 'path2_owned_composes.json')


def _load_owned_composes():
    """首次使用时从磁盘恢复归属记录；损坏文件按空处理。"""
    global _OWNED_LOADED
    if _OWNED_LOADED:
        return
    _OWNED_LOADED = True
    try:
        with open(_owned_store_path(), 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except Exception:
        return
    for item in (data.get('windows') or []):
        try:
            hwnd = int(item.get('hwnd') or 0)
        except Exception:
            continue
        if not hwnd:
            continue
        _OWNED_COMPOSES.add(hwnd)
        _OWNED_META[hwnd] = {
            'pid': int(item.get('pid') or 0),
            'title': str(item.get('title') or ''),
            'class': str(item.get('class') or ''),
            'created_at': str(item.get('created_at') or ''),
        }


def _save_owned_composes():
    """原子写入归属记录；失败静默（不影响发送主流程）。"""
    _load_owned_composes()
    path = _owned_store_path()
    windows = []
    for hwnd in sorted(_OWNED_COMPOSES):
        meta = _OWNED_META.get(hwnd) or {}
        windows.append({
            'hwnd': int(hwnd),
            'pid': int(meta.get('pid') or 0),
            'title': str(meta.get('title') or ''),
            'class': str(meta.get('class') or ''),
            'created_at': str(meta.get('created_at') or ''),
        })
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp = path + '.tmp'
        with open(temp, 'w', encoding='utf-8') as handle:
            json.dump({'version': 1, 'windows': windows}, handle, ensure_ascii=False)
        os.replace(temp, path)
    except Exception:
        pass


def _remember_owned_compose(compose):
    _load_owned_composes()
    hwnd = int(compose.get('hwnd') or 0)
    if not hwnd:
        return
    _OWNED_COMPOSES.add(hwnd)
    _OWNED_META[hwnd] = {
        'pid': int(compose.get('pid') or 0),
        'title': str(compose.get('title') or ''),
        'class': str(compose.get('class') or ''),
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }
    _save_owned_composes()


def _forget_owned_compose(hwnd):
    try:
        hwnd = int(hwnd or 0)
    except Exception:
        return
    _OWNED_COMPOSES.discard(hwnd)
    _OWNED_META.pop(hwnd, None)
    _save_owned_composes()


def _owned_matches(window, meta):
    """校验窗口是否仍是记录中的那个 Foxmail 撰写窗口。"""
    meta = meta or {}
    if meta.get('pid') and int(window.get('pid') or 0) != int(meta['pid']):
        return False
    if meta.get('class') and str(window.get('class') or '') != str(meta['class']):
        return False
    return True


def _owned_compose_windows():
    """返回当前仍存活且确实属于本工具的撰写窗口。

    重启后 hwnd 可能被系统复用，因此同时校验 pid 和窗口类；仅句柄相同时
    仍要求记录里的进程号一致，避免关闭用户自己打开的窗口。
    """
    _load_owned_composes()
    result = []
    for window in _list_composes(visible_only=False):
        hwnd = int(window.get('hwnd') or 0)
        if hwnd not in _OWNED_COMPOSES:
            continue
        if _owned_matches(window, _OWNED_META.get(hwnd)):
            result.append(window)
    return result


def _cleanup_owned_composes(log):
    """关闭本工具上次遗留的撰写窗口；返回 (是否可继续, 是否关闭过窗口)。

    归属记录会跨进程保存，因此程序重启后仍能识别 08:21:39 那类残留窗口；
    同时校验 Foxmail pid/窗口类，用户自己打开的草稿一律不动。
    """
    cleaned = False
    for window in _owned_compose_windows():
        hwnd = int(window.get('hwnd') or 0)
        if win_utils.close_window(hwnd, wait_seconds=2.0):
            _forget_owned_compose(hwnd)
            cleaned = True
            log.append('已关闭本工具上次残留的撰写窗口：%s' % (window.get('title') or hwnd))
        else:
            log.append('无法关闭本工具上次残留的撰写窗口（hwnd=%s）' % hwnd)
            return False, cleaned
    live_windows = {int(window.get('hwnd') or 0): window
                    for window in _list_composes(visible_only=False)}
    stale = [hwnd for hwnd in _OWNED_COMPOSES
             if hwnd not in live_windows
             or not _owned_matches(live_windows[hwnd], _OWNED_META.get(hwnd))]
    for hwnd in stale:
        _OWNED_COMPOSES.discard(hwnd)
        _OWNED_META.pop(hwnd, None)
    if stale or cleaned:
        _save_owned_composes()
    return True, cleaned


def _wait_compose_closed(cfg, timeout):
    """等待撰写窗口关闭；返回是否已关闭。"""
    deadline = time.time() + max(0.5, float(timeout or 0))
    while time.time() <= deadline:
        if not _find_compose_window(cfg):
            return True
        time.sleep(0.3)
    return False


def _visible_foxmail_dialogs(pid):
    """返回 Foxmail 进程当前可见的确认/提示对话框（不与撰写窗口混淆）。"""
    dialogs = []
    for window in win_utils.list_windows(''):
        if not win_utils.is_foxmail_window(window):
            continue
        if int(window.get('pid') or 0) != int(pid or 0):
            continue
        class_name = str(window.get('class') or '')
        if class_name == '#32770' or 'MessageForm' in class_name or 'Dialog' in class_name:
            dialogs.append(window)
    return dialogs


def _uia_attach(hwnd):
    """连接指定窗口的 UIA 包装；调用方负责捕获异常。"""
    from pywinauto import Application
    app = Application(backend='uia').connect(handle=int(hwnd), timeout=8)
    return app.window(handle=int(hwnd))


def _uia_invoke_menu(hwnd, label, prefer_invoke=True):
    """在窗口内找到标题包含 label 的菜单项并触发，成功返回 True。"""
    if not prefer_invoke and not _ensure_foreground(hwnd):
        return False
    try:
        window = _uia_attach(hwnd)
        for control in window.descendants():
            try:
                if control.element_info.control_type != 'MenuItem':
                    continue
                if label not in (control.window_text() or ''):
                    continue
                if prefer_invoke:
                    try:
                        control.iface_invoke.Invoke()
                    except Exception:
                        if not _ensure_foreground(hwnd):
                            return False
                        control.click_input()
                else:
                    control.click_input()
                return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def _uia_controls(window, class_name=None, control_type=None, automation_id=None):
    """按条件收集 UIA 控件，单个控件读取失败时跳过。"""
    matches = []
    for control in window.descendants():
        try:
            info = control.element_info
            if class_name and info.class_name != class_name:
                continue
            if control_type and info.control_type != control_type:
                continue
            if automation_id and info.automation_id != automation_id:
                continue
            matches.append(control)
        except Exception:
            continue
    return matches


def _body_automation_ids(cfg):
    """正文候选 automation id：配置优先，内置默认值兜底。"""
    raw = str(cfg.get('body_automation_ids')
              or cfg.get('body_automation_id') or '')
    custom = [part.strip() for part in
              raw.replace('|', ',').replace(';', ',').replace('\n', ',').split(',')
              if part.strip()]
    ordered = []
    for item in custom + list(BODY_AUTOMATION_IDS):
        if item not in ordered:
            ordered.append(item)
    return ordered


def _control_snapshot(control):
    """提取单个 UIA 控件的可诊断字段；失败返回 None。"""
    try:
        info = control.element_info
        rect = control.rectangle()
        return {
            'type': info.control_type or '',
            'class_name': info.class_name or '',
            'automation_id': info.automation_id or '',
            'title': control.window_text() or '',
            'rect': [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
        }
    except Exception:
        return None


def _dump_window_controls(window, limit=120, time_budget=30.0):
    """枚举窗口控件用于诊断；带数量与时间上限，避免长时间卡住。"""
    controls = []
    deadline = time.time() + max(1.0, float(time_budget or 30))
    truncated = False
    try:
        for control in window.descendants():
            if time.time() > deadline or len(controls) >= limit:
                truncated = True
                break
            snapshot = _control_snapshot(control)
            if snapshot:
                controls.append(snapshot)
    except Exception as exc:
        controls.append({'error': '控件枚举异常：%s' % exc})
    return controls, truncated


def _save_body_dump(hwnd, controls, automation_ids):
    """把正文定位失败时的控件快照写入 logs，返回文件路径（失败返回空串）。"""
    base = (os.path.dirname(sys.executable) if getattr(sys, 'frozen', False)
            else os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(base, 'logs', 'path2_body_dump_%s.json' %
                        datetime.now().strftime('%Y%m%d_%H%M%S'))
    data = {
        'ts': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'window': win_utils.get_window_info(hwnd),
        'window_rect': win_utils.get_window_rect(hwnd),
        'automation_ids': list(automation_ids),
        'controls': controls,
    }
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        return path
    except Exception:
        return ''


def _find_body_target(window, cfg, log):
    """在 body_wait 秒内查找正文控件。

    返回 (控件或 None, 定位方式, 最后一次诊断快照)。定位优先级：
    1. 配置/内置 automation id 精确匹配；
    2. 面积最大的 Document/Edit（正文通常远大于主题/收件人输入框）；
    3. 内嵌浏览器窗口类（仅用于坐标点击兜底）。
    """
    automation_ids = _body_automation_ids(cfg)
    try:
        wait_seconds = max(1.0, float(cfg.get('body_wait') or 8.0))
    except Exception:
        wait_seconds = 8.0
    deadline = time.time() + wait_seconds
    diagnostics = []
    attempt = 0
    while True:
        attempt += 1
        attempt_diag = []
        largest = None
        largest_area = 0
        class_target = None
        class_area = 0
        try:
            for control in window.descendants():
                if time.time() > deadline:
                    break
                try:
                    info = control.element_info
                except Exception:
                    continue
                automation_id = info.automation_id or ''
                if automation_id and automation_id in automation_ids:
                    log.append('已通过 automation_id 定位正文：%s（第 %d 次探测）' %
                               (automation_id, attempt))
                    return control, 'automation_id=%s' % automation_id, diagnostics
                control_type = info.control_type or ''
                class_name = info.class_name or ''
                is_class_hint = any(hint in class_name for hint in BODY_CLASS_HINTS)
                if (control_type not in ('Document', 'Edit', 'Pane', 'Custom')
                        and not is_class_hint and not automation_id):
                    continue
                try:
                    rect = control.rectangle()
                    width = int(rect.right) - int(rect.left)
                    height = int(rect.bottom) - int(rect.top)
                    area = max(0, width) * max(0, height)
                except Exception:
                    continue
                if len(attempt_diag) < 80:
                    snapshot = _control_snapshot(control)
                    if snapshot:
                        attempt_diag.append(snapshot)
                if width < BODY_MIN_WIDTH or height < BODY_MIN_HEIGHT:
                    continue
                if control_type in ('Document', 'Edit') and area > largest_area:
                    largest = control
                    largest_area = area
                if is_class_hint and area > class_area:
                    class_target = control
                    class_area = area
        except Exception as exc:
            attempt_diag.append({'error': '控件枚举异常：%s' % exc})
        diagnostics = attempt_diag
        if largest is not None:
            return largest, 'document/edit-largest', diagnostics
        if class_target is not None:
            return class_target, 'embedded-browser', diagnostics
        if time.time() >= deadline:
            break
        time.sleep(0.5)
    log.append('正文控件探测 %.0f 秒仍未匹配 automation id=%s' %
               (wait_seconds, '、'.join(automation_ids)))
    return None, '', diagnostics


def _body_click_point(compose_hwnd, target=None):
    """计算正文区域点击坐标：优先控件中心，否则使用撰写窗口中部。"""
    if target is not None:
        try:
            rect = target.rectangle()
            return ((int(rect.left) + int(rect.right)) // 2,
                    (int(rect.top) + int(rect.bottom)) // 2)
        except Exception:
            pass
    rect = win_utils.get_window_rect(compose_hwnd)
    if not rect:
        return None
    left, top, right, bottom = rect
    width = max(1, right - left)
    height = max(1, bottom - top)
    # 撰写窗口中下部是正文区；避开顶部收件人/主题栏
    return (left + int(width * 0.5), top + int(height * 0.58))


def _fill_body_compose(compose_hwnd, window, body, cfg, log, body_html=None):
    """将正文写入撰写窗口；有 HTML 时优先富文本，失败退回纯文本。"""
    def _paste_body(method):
        if body_html:
            if _paste_html(body_html, body, expected_hwnd=compose_hwnd):
                log.append('已填写富文本正文（%s）' % method)
                return True, ''
            log.append('HTML 粘贴失败，已退回纯文本')
        if not _paste_text(body, compose_hwnd):
            return False, '写入剪贴板/粘贴正文失败（前台已不是 Foxmail）'
        log.append('已填写正文（%s）' % method)
        return True, ''

    target, method, diagnostics = _find_body_target(window, cfg, log)
    dump_path = ''
    if target is None:
        # 完全没有候选控件时，补一次全量快照，便于从日志定位正文控件
        if not diagnostics:
            diagnostics, _ = _dump_window_controls(window, limit=80, time_budget=10.0)
        if diagnostics:
            dump_path = _save_body_dump(compose_hwnd, diagnostics,
                                        _body_automation_ids(cfg))
            if dump_path:
                log.append('正文控件诊断已写入：%s' % dump_path)

    if target is not None:
        focused = False
        try:
            target.set_focus()
            focused = True
        except Exception:
            try:
                target.click_input()
                focused = True
            except Exception:
                pass
        if focused:
            time.sleep(0.15)
            if not _ensure_foreground(compose_hwnd):
                return False, '撰写窗口不在前台，已取消粘贴正文（当前前台：%s）' % win_utils.describe_foreground()
            return _paste_body(method)

    if not cfg.get('body_click_fallback', True):
        suffix = '（诊断文件：%s）' % dump_path if dump_path else ''
        return False, '未找到正文编辑区%s' % suffix

    point = _body_click_point(compose_hwnd, target)
    if not point:
        return False, '未找到正文编辑区，且无法获取撰写窗口坐标'
    if not _ensure_foreground(compose_hwnd):
        return False, '撰写窗口不在前台，已取消正文坐标点击（当前前台：%s）' % win_utils.describe_foreground()
    if not win_utils.click_screen_point(point[0], point[1], expected_hwnd=compose_hwnd):
        return False, '正文区域坐标点击失败（写入剪贴板前已取消）'
    time.sleep(0.2)
    if not _ensure_foreground(compose_hwnd):
        return False, '坐标点击后撰写窗口不在前台，已取消粘贴正文'
    ok, error = _paste_body('兼容模式')
    if not ok:
        suffix = '；诊断文件：%s' % dump_path if dump_path else ''
        return False, error + suffix
    suffix = '；诊断文件：%s' % dump_path if dump_path else ''
    log.append('未识别正文控件，已点击正文区域后粘贴%s' % suffix)
    return True, ''


def _ensure_foreground(hwnd):
    """确保目标是前台 Foxmail 窗口；失败返回 False，调用方应取消按键。"""
    def _ok():
        return bool(win_utils.is_foxmail_window({'hwnd': hwnd})
                    and win_utils.is_window_foreground(hwnd)
                    and win_utils.is_foreground_foxmail(hwnd))
    if _ok():
        return True
    return bool(win_utils.activate_window(hwnd) and _ok())


def recipient_text(draft, cfg):
    """生成写入 Foxmail 收件人框的文本。

    cfg['fill_full_info'] 为 True 时优先使用“姓名 厂别 <邮箱>”完整条目，
    否则只填写纯邮箱地址。
    """
    draft = draft or {}
    cfg = cfg or {}
    if cfg.get('fill_full_info', True):
        entries = [str(item).strip() for item in (draft.get('to_entries') or [])
                   if str(item).strip()]
        if entries:
            return '; '.join(entries)
    addrs = [str(item).strip() for item in (draft.get('to_addrs') or [])
             if str(item).strip()]
    return '; '.join(addrs)


def _uia_fill_compose(compose_hwnd, draft, log, cfg=None):
    """用 UIA 精确定位收件人/主题/正文并粘贴，成功返回 (True, '')。"""
    try:
        window = _uia_attach(compose_hwnd)
    except Exception as exc:
        return False, '无法连接撰写窗口：%s' % exc

    to_text = recipient_text(draft, cfg or {})
    if to_text:
        fields = _uia_controls(window, class_name='TFMZRichEdit.UnicodeClass')
        if not fields:
            return False, '未找到收件人输入框（Foxmail 版本可能不兼容）'
        fields.sort(key=lambda item: item.rectangle().top)
        try:
            fields[0].set_focus()
            time.sleep(0.15)
        except Exception as exc:
            return False, '无法聚焦收件人输入框：%s' % exc
        if not _ensure_foreground(compose_hwnd):
            return False, '撰写窗口不在前台，已取消粘贴收件人（当前前台：%s）' % win_utils.describe_foreground()
        if not _paste_text(to_text, compose_hwnd):
            return False, '写入剪贴板/粘贴收件人失败（前台已不是 Foxmail）'
        time.sleep(0.2)
        if not win_utils.send_hotkey_if_foreground(compose_hwnd, 'enter'):
            return False, '确认收件人时前台已不是 Foxmail，已取消（当前前台：%s）' % win_utils.describe_foreground()
        log.append('已填写收件人：%s' % to_text)

    subject = str(draft.get('subject') or '')
    if subject:
        target = None
        candidates = _uia_controls(window, class_name='TFMEdit.UnicodeClass')
        for control in candidates:
            try:
                if (control.parent().window_text() or '') == SUBJECT_PANEL:
                    target = control
                    break
            except Exception:
                continue
        if target is None and candidates:
            target = candidates[0]
        if target is None:
            return False, '未找到主题输入框'
        try:
            target.set_focus()
            time.sleep(0.15)
        except Exception as exc:
            return False, '无法聚焦主题输入框：%s' % exc
        if not _ensure_foreground(compose_hwnd):
            return False, '撰写窗口不在前台，已取消粘贴主题（当前前台：%s）' % win_utils.describe_foreground()
        if not _paste_text(subject, compose_hwnd):
            return False, '写入剪贴板/粘贴主题失败（前台已不是 Foxmail）'
        log.append('已填写主题')

    body = str(draft.get('body') or '')
    body_html = str(draft.get('body_html') or '')
    if body or body_html:
        filled, error = _fill_body_compose(compose_hwnd, window, body, cfg or {}, log,
                                           body_html=body_html or None)
        if not filled:
            return False, error
    return True, ''


def _uia_attach_files(compose_hwnd, paths, pid=None):
    """点击“附件”，在标准文件对话框中一次填入全部路径。成功返回 True。"""
    paths = [os.path.abspath(p) for p in (paths or []) if p and os.path.isfile(p)]
    if not paths:
        return False
    if not _ensure_foreground(compose_hwnd):
        return False
    if not _uia_invoke_menu(compose_hwnd, '附件', prefer_invoke=False):
        return False
    deadline = time.time() + 6.0
    dialog = None
    while time.time() <= deadline:
        for window in win_utils.list_windows('', visible_only=True, class_keyword='#32770'):
            if not win_utils.is_foxmail_window(window):
                continue
            if pid is not None and int(window.get('pid') or 0) != int(pid):
                continue
            dialog = window
            break
        if dialog:
            break
        time.sleep(0.3)
    if not dialog:
        return False
    try:
        from pywinauto import Application
        app = Application(backend='win32').connect(handle=int(dialog['hwnd']), timeout=6)
        window = app.window(handle=int(dialog['hwnd']))
        window['Edit'].set_edit_text(' '.join('"%s"' % p for p in paths))
        time.sleep(0.25)
        for label in ('打开(&O)', '打开(O)', '打开'):
            try:
                window[label].click()
                break
            except Exception:
                continue
        else:
            return False
        deadline = time.time() + 8.0
        while time.time() <= deadline:
            try:
                remaining = [w for w in win_utils.list_windows('', class_keyword='#32770')
                             if win_utils.is_foxmail_window(w)
                             and (pid is None or int(w.get('pid') or 0) == int(pid))]
                if not remaining:
                    break
            except Exception:
                break
            time.sleep(0.3)
        # 以撰写窗口附件列表中的文件名验证，避免“对话框已关但未附加”
        time.sleep(1.0)
        try:
            window = _uia_attach(compose_hwnd)
            names = {str(c.window_text()) for c in _uia_controls(window, control_type='ListItem')}
            return all(os.path.basename(p) in names for p in paths)
        except Exception:
            return False
    except Exception:
        return False


def _uia_click_send(compose_hwnd):
    """点击“发送”按钮；返回 clicked / disabled / missing / no_foreground。"""
    if not _ensure_foreground(compose_hwnd):
        return 'no_foreground'
    try:
        window = _uia_attach(compose_hwnd)
        for control in _uia_controls(window, control_type='Button'):
            try:
                if (control.window_text() or '') != '发送':
                    continue
                if not control.is_enabled():
                    return 'disabled'
                try:
                    # Foxmail 工具栏是自绘按钮，真实鼠标点击比 InvokePattern 更可靠
                    control.click_input()
                except Exception:
                    control.iface_invoke.Invoke()
                return 'clicked'
            except Exception:
                continue
    except Exception:
        return 'missing'
    return 'missing'


def _uia_focus(exe, title_re='Foxmail', timeout=8):
    """用 pywinauto 连接并聚焦主窗口；失败返回 False（不影响后续键盘宏）。"""
    if not exe or not _module_available('pywinauto'):
        return False
    try:
        from pywinauto import Application
        app = Application(backend='uia').connect(path=exe, timeout=timeout)
        window = app.window(title_re=title_re)
        window.wait('exists ready', timeout=timeout)
        window.set_focus()
        return True
    except Exception:
        return False


def _paste_text(text, expected_hwnd=None):
    if not win_utils.set_clipboard_text(text or ''):
        return False
    if expected_hwnd:
        return win_utils.send_hotkey_if_foreground(expected_hwnd, 'ctrl+v')
    return False


def _paste_html(html, plain_text, expected_hwnd=None):
    """把富文本写入剪贴板并粘贴；失败返回 False 供调用方退回纯文本。"""
    if not html:
        return False
    if not win_utils.set_clipboard_html(html, plain_text or ''):
        return False
    if expected_hwnd:
        return win_utils.send_hotkey_if_foreground(expected_hwnd, 'ctrl+v')
    return False


def _paste_files(paths, expected_hwnd=None):
    if not win_utils.set_clipboard_files(paths or []):
        return False
    time.sleep(0.2)
    if expected_hwnd:
        return win_utils.send_hotkey_if_foreground(expected_hwnd, 'ctrl+v')
    return False


def _validate_draft(draft):
    draft = draft or {}
    subject = str(draft.get('subject') or '').strip()
    body = str(draft.get('body') or '').strip()
    body_html = str(draft.get('body_html') or '').strip()
    attachments = [p for p in (draft.get('attachments') or []) if p and os.path.isfile(p)]
    if not subject and not body and not body_html and not attachments:
        return False, '邮件主题、正文、附件均为空，无可自动化内容'
    return True, ''


def _build_plan(draft, cfg):
    to_text = recipient_text(draft, cfg)
    attachments = [os.path.basename(p) for p in (draft.get('attachments') or []) if p]
    steps = [
        '找到并激活 Foxmail 主窗口（按 TFoxMainFrm 窗体类定位，避免误匹配资源管理器）',
        '通过主窗口“写邮件”菜单打开撰写窗口（UIA；失败才退回快捷键 %s）' %
        cfg.get('compose_hotkey', 'ctrl+n'),
        '确认撰写窗口（TFoxComposeForm）已出现，未出现则取消，避免误输入',
        '在收件人输入框粘贴：%s，回车确认' % (to_text or '（无）'),
        'UIA 定位主题框并粘贴主题（无 pywinauto 时按 Tab %s 次）' % cfg.get('subject_tabs', 1),
        'UIA 定位正文并粘贴（无 pywinauto 时按 Tab %s 次）' % cfg.get('body_tabs', 1),
    ]
    if attachments:
        steps.append('通过“附件”菜单在文件对话框中一次添加：%s' % '、'.join(attachments))
    steps.append('点击撰写窗口“发送”按钮（失败才退回快捷键 %s）' % cfg.get('send_hotkey', 'ctrl+enter'))
    if cfg.get('post_send_confirm', True):
        steps.append('等待发送确认弹窗并发送 %s' % cfg.get('confirm_hotkey', 'enter'))
    return steps


def _run_impl(draft, config, force=False, dry_run=None):
    """执行路径二基础流程；dry_run 默认取配置（默认 true）。"""
    cfg = _path2_config(config)
    if dry_run is None:
        dry_run = bool(cfg.get('dry_run', True))
    valid, message = _validate_draft(draft)
    if not valid:
        return {'success': False, 'path': 'path2', 'message': message}

    gate = evaluate_gate(config)
    log = []
    plan = _build_plan(draft, cfg)
    exe = win_utils.find_foxmail_exe(cfg.get('foxmail_exe'))
    window = win_utils.find_foxmail_main_window(cfg.get('window_title') or 'Foxmail')
    info = {
        'path': 'path2', 'dry_run': bool(dry_run), 'gate': gate, 'plan': plan,
        'foxmail_exe': exe,
        'main_window': window,
        'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    }

    if dry_run:
        warnings = []
        log.append('试运行：仅校验并输出执行计划，不会发送任何按键或邮件')
        log.append('闸门：%s' % ('允许执行' if gate['allowed'] else '；'.join(gate['reasons'])))
        if not gate['allowed']:
            warnings.append('空闲/时间窗闸门未通过：%s' % '；'.join(gate['reasons']))
        if not exe:
            warnings.append('未探测到 Foxmail.exe，真正执行时需在路径配置中填写完整路径')
        if not window:
            warnings.append('当前未检测到 Foxmail 窗口，真正执行时将尝试启动 Foxmail')
        for item in warnings:
            log.append('警告：' + item)
        return {'success': True, 'path': 'path2', 'dry_run': True,
                'ready': not warnings,
                'warnings': warnings,
                'message': '试运行完成（未发送任何按键）' if not warnings
                           else '试运行完成，但有 %d 项需注意' % len(warnings),
                'log': log, 'info': info}

    if not gate['allowed'] and not force:
        return {'success': False, 'path': 'path2',
                'message': '空闲/时间窗闸门未通过：%s' % '；'.join(gate['reasons']),
                'hint': '可在配置中调整空闲分钟/时间窗口，或勾选“强制运行”',
                'log': log, 'info': info}

    try:
        if not window:
            if not exe:
                return {'success': False, 'path': 'path2',
                        'message': '未找到 Foxmail.exe，无法启动 Foxmail',
                        'hint': '请在路径配置中填写 Foxmail.exe 完整路径',
                        'log': log, 'info': info}
            log.append('启动 Foxmail：%s' % exe)
            subprocess.Popen([exe], cwd=os.path.dirname(exe))
            window = win_utils.wait_for_foxmail_main_window(
                cfg.get('window_title') or 'Foxmail',
                timeout=float(cfg.get('launch_wait') or 20))
            if not window:
                return {'success': False, 'path': 'path2',
                        'message': '等待 Foxmail 主窗口超时',
                        'hint': '请确认 Foxmail 已登录且进程为 Foxmail.exe',
                        'log': log, 'info': info}

        # Foxmail 的主界面是标题为空的 TFoxMainFrm，可能被隐藏；先显示再激活
        main_form = win_utils.find_foxmail_window_by_class('TFoxMainFrm', visible_only=False)
        if main_form:
            win_utils.show_window(main_form['hwnd'])
            target = main_form
        else:
            target = window
        log.append('激活主窗口：%s（%s）' % (target['title'] or 'Foxmail 主界面', target['class']))
        activated = win_utils.activate_window(target['hwnd'])
        if not activated:
            _uia_focus(exe or win_utils.find_foxmail_exe(), cfg.get('window_title') or 'Foxmail')
            time.sleep(0.3)
            activated = win_utils.activate_window(target['hwnd'])
        if not activated:
            return {'success': False, 'path': 'path2', 'dry_run': False,
                    'message': '无法将 Foxmail 窗口切换到前台，已取消自动化（避免误输入到其他窗口）',
                    'hint': '请先手动点击 Foxmail 窗口，或确认本工具与 Foxmail 权限级别一致',
                    'log': log, 'info': info}
        time.sleep(float(cfg.get('step_delay_ms') or 300) / 1000.0)

        cleanup_ok, cleaned = _cleanup_owned_composes(log)
        if not cleanup_ok:
            return {'success': False, 'path': 'path2', 'dry_run': False,
                    'message': '检测到本工具上次残留的撰写窗口，且无法自动关闭',
                    'hint': '请手动关闭残留的“写邮件”窗口后重试（不会覆盖用户自己的草稿）',
                    'log': log, 'info': info}
        existing = _find_compose_window(cfg)
        if existing:
            return {'success': False, 'path': 'path2',
                    'message': '检测到已有打开的撰写窗口：%s' % existing['title'],
                    'hint': '为避免覆盖正在编辑的邮件，请先手动关闭该撰写窗口后重试',
                    'log': log, 'info': info}

        compose_wait = float(cfg.get('compose_wait') or 2.5)
        compose = None
        form = win_utils.find_foxmail_window_by_class('TFoxMainFrm', visible_only=False)
        if form and _module_available('pywinauto'):
            if _uia_invoke_menu(form['hwnd'], '写邮件'):
                log.append('已通过主窗口“写邮件”菜单打开撰写窗口')
                compose = win_utils.wait_for_foxmail_window_by_class(COMPOSE_CLASS, timeout=max(compose_wait, 3.0))
            if not compose and _uia_invoke_menu(form['hwnd'], '写邮件', prefer_invoke=False):
                log.append('菜单触发未产生窗口，已改为鼠标点击“写邮件”重试')
                compose = win_utils.wait_for_foxmail_window_by_class(COMPOSE_CLASS, timeout=max(compose_wait, 3.0))
        if not compose:
            compose_hotkey = cfg.get('compose_hotkey') or 'ctrl+n'
            log.append('菜单打开未成功，尝试快捷键：%s' % compose_hotkey)
            hotkey_hwnd = target['hwnd']
            if not _ensure_foreground(hotkey_hwnd):
                return {'success': False, 'path': 'path2', 'dry_run': False,
                        'message': 'Foxmail 主窗口不在前台，已取消快捷键（当前前台：%s）' % win_utils.describe_foreground(),
                        'hint': '请先手动点击 Foxmail 窗口后重试',
                        'log': log, 'info': info}
            if not win_utils.send_hotkey_if_foreground(hotkey_hwnd, compose_hotkey):
                return {'success': False, 'path': 'path2',
                        'message': '快捷键解析失败或前台已不是 Foxmail：%s（当前前台：%s）' %
                                   (compose_hotkey, win_utils.describe_foreground()),
                        'log': log, 'info': info}
            compose = win_utils.wait_for_foxmail_window_by_class(COMPOSE_CLASS, timeout=compose_wait)
        if not compose and _module_available('pywinauto'):
            # 最后一次重试：恢复主窗口并用真实鼠标点击“写邮件”（部分环境
            # 首次 Invoke 后菜单状态未复位，快捷键也不会产生窗口）
            form2 = win_utils.find_foxmail_window_by_class('TFoxMainFrm', visible_only=False)
            if form2:
                win_utils.show_window(form2['hwnd'])
                if _uia_invoke_menu(form2['hwnd'], '写邮件', prefer_invoke=False):
                    log.append('快捷键未产生窗口，已恢复主窗口并再次点击“写邮件”重试')
                    compose = win_utils.wait_for_foxmail_window_by_class(
                        COMPOSE_CLASS, timeout=max(compose_wait + 1.0, 4.0))
        if not compose:
            log.append('撰写窗口定位失败，当前可见 Foxmail 窗口：%s' %
                       '；'.join('%s(%s)' % (w.get('title') or w.get('class'), w.get('hwnd'))
                                 for w in win_utils.list_foxmail_windows('', visible_only=True)))
            return {'success': False, 'path': 'path2', 'dry_run': False,
                    'message': '未能打开 Foxmail 撰写窗口，已取消（不向其他窗口输入任何内容）',
                    'hint': '请确认 Foxmail 已登录且可手动点击“写邮件”；若使用自定义客户端请校准窗口类',
                    'log': log, 'info': info}
        composes = win_utils.list_foxmail_windows('', class_keyword=COMPOSE_CLASS)
        if len(composes) > 1:
            return {'success': False, 'path': 'path2', 'dry_run': False,
                    'message': '检测到 %d 个可见的撰写窗口，无法确定目标，已取消' % len(composes),
                    'hint': '请关闭多余的“写邮件”窗口，只保留一个后重试',
                    'log': log, 'info': info}
        _remember_owned_compose(compose)
        log.append('已定位撰写窗口：%s' % compose['title'])
        win_utils.show_window(compose['hwnd'])
        if not _ensure_foreground(compose['hwnd']):
            return {'success': False, 'path': 'path2', 'dry_run': False,
                    'message': '无法将撰写窗口切换到前台，已取消（当前前台：%s）' % win_utils.describe_foreground(),
                    'hint': '请保持 Foxmail 窗口在前台后重试；若 Foxmail 以管理员运行，请同样以管理员运行本工具',
                    'log': log, 'info': info}
        time.sleep(float(cfg.get('step_delay_ms') or 300) / 1000.0)

        if _module_available('pywinauto'):
            filled, error = _uia_fill_compose(compose['hwnd'], draft, log, cfg)
            if not filled:
                return {'success': False, 'path': 'path2',
                        'message': '填写邮件内容失败：%s' % error,
                        'hint': '撰写窗口保持打开，可手动补全；本次未执行发送',
                        'log': log, 'info': info}
        else:
            if not _ensure_foreground(compose['hwnd']):
                return {'success': False, 'path': 'path2',
                        'message': '撰写窗口不在前台，已取消键盘宏填写',
                        'log': log, 'info': info}
            log.append('pywinauto 不可用，改用键盘宏填写（建议安装 pywinauto 以提高稳定性）')
            compose_hwnd = compose['hwnd']

            def _macro_key(spec):
                return win_utils.send_hotkey_if_foreground(compose_hwnd, spec)

            to_text = recipient_text(draft, cfg)
            if to_text:
                if not _paste_text(to_text, compose_hwnd):
                    return {'success': False, 'path': 'path2',
                            'message': '写入剪贴板/粘贴收件人失败（前台已不是 Foxmail）',
                            'log': log, 'info': info}
                time.sleep(0.2)
                if not _macro_key('enter'):
                    return {'success': False, 'path': 'path2',
                            'message': '确认收件人时前台已不是 Foxmail，已取消（当前前台：%s）' % win_utils.describe_foreground(),
                            'log': log, 'info': info}
                log.append('已填写收件人：%s' % to_text)
            time.sleep(float(cfg.get('step_delay_ms') or 300) / 1000.0)
            for _ in range(max(0, int(cfg.get('subject_tabs') or 0))):
                if not _macro_key('tab'):
                    return {'success': False, 'path': 'path2',
                            'message': '切换主题框时前台已不是 Foxmail，已取消（当前前台：%s）' % win_utils.describe_foreground(),
                            'log': log, 'info': info}
                time.sleep(0.08)
            if draft.get('subject'):
                if not _paste_text(str(draft.get('subject')), compose_hwnd):
                    return {'success': False, 'path': 'path2',
                            'message': '粘贴主题失败（前台已不是 Foxmail）',
                            'log': log, 'info': info}
                log.append('已填写主题')
            time.sleep(float(cfg.get('step_delay_ms') or 300) / 1000.0)
            for _ in range(max(0, int(cfg.get('body_tabs') or 0))):
                if not _macro_key('tab'):
                    return {'success': False, 'path': 'path2',
                            'message': '切换正文框时前台已不是 Foxmail，已取消（当前前台：%s）' % win_utils.describe_foreground(),
                            'log': log, 'info': info}
                time.sleep(0.08)
            body = str(draft.get('body') or '')
            body_html = str(draft.get('body_html') or '')
            if body or body_html:
                pasted_html = bool(body_html and _paste_html(body_html, body, compose_hwnd))
                if pasted_html:
                    log.append('已填写富文本正文')
                else:
                    if body_html:
                        log.append('HTML 粘贴失败，已退回纯文本')
                    if not _paste_text(body, compose_hwnd):
                        return {'success': False, 'path': 'path2',
                                'message': '粘贴正文失败（前台已不是 Foxmail）',
                                'log': log, 'info': info}
                    log.append('已填写正文')

        attachments = [p for p in (draft.get('attachments') or []) if p and os.path.isfile(p)]
        if attachments:
            if _module_available('pywinauto'):
                added = _uia_attach_files(compose['hwnd'], attachments, compose.get('pid'))
            else:
                added = _ensure_foreground(compose['hwnd']) and _paste_files(attachments, compose['hwnd'])
            if not added:
                return {'success': False, 'path': 'path2',
                        'message': '附件自动添加失败，已取消发送（避免发出缺少附件的邮件）',
                        'hint': '撰写窗口保持打开，请手动添加附件后发送：%s' %
                                '、'.join(os.path.basename(p) for p in attachments),
                        'log': log, 'info': info}
            log.append('已添加附件：%s' % '、'.join(os.path.basename(p) for p in attachments))

        time.sleep(float(cfg.get('step_delay_ms') or 300) / 1000.0)
        send_status = 'missing'
        if _module_available('pywinauto'):
            send_status = _uia_click_send(compose['hwnd'])
        if send_status == 'disabled':
            return {'success': False, 'path': 'path2', 'dry_run': False,
                    'message': '“发送”按钮当前不可用，已取消（通常是收件人未填写或账号离线）',
                    'hint': '撰写窗口保持打开，请检查收件人与 Foxmail 登录状态后手动发送',
                    'log': log, 'info': info}
        if send_status == 'clicked':
            log.append('已点击撰写窗口“发送”按钮')
        else:
            if send_status == 'no_foreground':
                return {'success': False, 'path': 'path2',
                        'message': '发送前撰写窗口不在前台，已取消',
                        'hint': '撰写窗口保持打开，请手动点击发送',
                        'log': log, 'info': info}
            if not _ensure_foreground(compose['hwnd']):
                return {'success': False, 'path': 'path2',
                        'message': '发送前撰写窗口不在前台，已取消按键（当前前台：%s）' % win_utils.describe_foreground(),
                        'hint': '撰写窗口保持打开，请手动点击发送',
                        'log': log, 'info': info}
            send_hotkey = cfg.get('send_hotkey') or 'ctrl+enter'
            if not win_utils.send_hotkey_if_foreground(compose['hwnd'], send_hotkey):
                return {'success': False, 'path': 'path2',
                        'message': '发送快捷键解析失败或前台已不是 Foxmail：%s（当前前台：%s）' %
                                   (send_hotkey, win_utils.describe_foreground()),
                        'log': log, 'info': info}
            log.append('已发送快捷键：%s' % send_hotkey)
        time.sleep(float(cfg.get('send_wait') or 1.5))
        dialogs = _visible_foxmail_dialogs(compose.get('pid'))
        if cfg.get('post_send_confirm', True) and dialogs:
            log.append('检测到确认弹窗：%s' % dialogs[0]['title'])
            confirm = cfg.get('confirm_hotkey') or 'enter'
            if win_utils.send_hotkey_if_foreground(dialogs[0]['hwnd'], confirm):
                log.append('已发送确认按键：%s' % confirm)
            else:
                log.append('确认弹窗不在前台，已跳过按键（当前前台：%s）' % win_utils.describe_foreground())
            time.sleep(0.8)
        elif cfg.get('post_send_confirm', True):
            log.append('未检测到确认弹窗，跳过确认按键（避免回车误触主窗口）')

        closed = _wait_compose_closed(cfg, max(float(cfg.get('send_wait') or 1.5), 6.0))
        if not closed:
            return {'success': False, 'path': 'path2', 'dry_run': False,
                    'message': '已执行发送动作，但撰写窗口仍未关闭，Foxmail 可能提示必填项或发送确认',
                    'hint': '请查看 Foxmail 窗口提示并手动完成；不要把本结果当作已发送',
                    'log': log, 'info': info}
        _forget_owned_compose(compose['hwnd'])
        return {'success': True, 'path': 'path2',
                'message': 'Foxmail 已关闭撰写窗口，邮件已进入发送流程，请在“已发送”中确认',
                'log': log, 'info': info}
    except Exception as exc:
        return {'success': False, 'path': 'path2', 'message': '自动化执行异常：%s' % exc,
                'detail': traceback.format_exc(limit=6),
                'log': log, 'info': info}


def run(draft, config, force=False, dry_run=None):
    """把路径二自动化提交到单 STA 工作线程，并限制单次执行时长。

    串行执行避免多个请求同时操作 Foxmail；超时说明 UIA 调用可能已卡死，
    隔离旧线程并返回失败，下一次请求会自动换用新的 STA 线程。
    """
    cfg = _path2_config(config)
    if dry_run is None:
        dry_run = bool(cfg.get('dry_run', True))
    timeout = run_timeout_seconds(config)
    if not _RUN_LOCK.acquire(blocking=False):
        return {'success': False, 'path': 'path2', 'dry_run': bool(dry_run),
                'message': '已有路径二任务正在执行，请等待其完成后再试',
                'hint': '同一个 Foxmail 窗口不能被两个自动化任务同时操作',
                'log': []}
    try:
        worker = _ensure_worker()
        box = {'done': threading.Event(), 'result': None}
        worker['queue'].put((box, draft, config, bool(force), dry_run))
        if not box['done'].wait(timeout):
            _quarantine_worker(worker)
            return {'success': False, 'path': 'path2', 'dry_run': bool(dry_run),
                    'timeout': True,
                    'message': '路径二执行超时（%.0f 秒），已中止本次自动化' % timeout,
                    'hint': 'Foxmail/UIA 可能无响应：请手动检查 Foxmail 窗口后重试，必要时重启 Foxmail',
                    'log': ['工作线程超时，已隔离；下次执行将使用新的 STA 线程']}
        return box['result'] or {'success': False, 'path': 'path2',
                                 'message': '工作线程未返回结果'}
    finally:
        _RUN_LOCK.release()


def dump_windows(keyword='Foxmail'):
    windows = win_utils.list_foxmail_windows('', class_keyword='TFox')
    windows += win_utils.list_foxmail_windows(keyword, class_keyword='TApplication')
    if not windows:
        windows = [w for w in win_utils.list_foxmail_windows(keyword)
                   if '资源管理器' not in w.get('title', '') and 'Explorer' not in w.get('title', '')]
    return {'success': True, 'windows': windows}


def dump_controls(keyword='Foxmail', limit=120, target=None, hwnd=None):
    """导出指定窗口的控件树，供校准时参考。

    target='compose' 时优先导出当前撰写窗口，直接用于核对正文控件；
    也可传 hwnd 精确指定窗口。
    """
    if not _module_available('pywinauto'):
        return {'success': False, 'message': 'pywinauto 未安装，无法导出控件树',
                'hint': 'pip install pywinauto'}
    try:
        from pywinauto import Application, Desktop
    except Exception as exc:
        return {'success': False, 'message': 'pywinauto 导入失败：%s' % exc}
    try:
        limit = max(1, min(int(limit or 120), 400))
        target_window = None
        window_info = None
        if hwnd or str(target or '').lower() == 'compose':
            if hwnd:
                window_info = win_utils.get_window_info(hwnd)
            else:
                window_info = _find_compose_window({})
            if not window_info:
                return {'success': False,
                        'message': '未找到撰写窗口，请先手动打开“写邮件”窗口后重试'}
            app = Application(backend='uia').connect(handle=int(window_info['hwnd']), timeout=8)
            target_window = app.window(handle=int(window_info['hwnd']))
        # 主界面标题为空，优先按窗体类连接；其他关键字再按标题匹配
        if target_window is None and str(keyword).strip().lower() in ('', 'foxmail'):
            candidates = win_utils.list_foxmail_windows('', visible_only=False,
                                                        class_keyword='TFoxMainFrm')
            candidates += win_utils.list_foxmail_windows('Foxmail', visible_only=False,
                                                         class_keyword='TApplication')
            main_form = candidates[0] if candidates else None
            if main_form:
                app = Application(backend='uia').connect(handle=main_form['hwnd'], timeout=8)
                target_window = app.window(handle=main_form['hwnd'])
                window_info = main_form
        if target_window is None:
            desktop = Desktop(backend='uia')
            for window in desktop.windows():
                try:
                    title = window.window_text()
                except Exception:
                    continue
                if '资源管理器' in str(title) or 'Explorer' in str(title):
                    continue
                if keyword.lower() in str(title).lower():
                    target_window = window
                    try:
                        window_info = win_utils.get_window_info(int(window.handle))
                    except Exception:
                        window_info = None
                    break
        if target_window is None:
            return {'success': False, 'message': '未找到标题包含“%s”的窗口' % keyword}
        controls, truncated = _dump_window_controls(target_window, limit=limit)
        return {
            'success': True,
            'window_title': target_window.window_text(),
            'window_hwnd': (window_info or {}).get('hwnd'),
            'window_class': (window_info or {}).get('class'),
            'truncated': truncated,
            'controls': controls,
        }
    except Exception as exc:
        return {'success': False, 'message': '控件树导出失败：%s' % exc}


def precheck(config, force=False):
    """路径二前置校验：依赖、Foxmail、空闲闸门、草稿条件。"""
    cfg = _path2_config(config)
    checks = []
    checks.append(_check('运行平台', 'pass' if sys.platform == 'win32' else 'fail',
                         '当前系统：%s' % sys.platform,
                         '' if sys.platform == 'win32' else 'GUI 自动化仅支持 Windows'))

    pwa = _module_available('pywinauto')
    comtypes = _module_available('comtypes')
    checks.append(_check('pywinauto（开源 GUI 自动化库）', 'pass' if pwa else 'warn',
                         '已安装' if pwa else '未安装（将退回键盘宏，UIA 精确定位/控件探测不可用）',
                         '' if pwa else 'pip install pywinauto'))
    checks.append(_check('comtypes（pywinauto 依赖）', 'pass' if comtypes else 'warn',
                         '已安装' if comtypes else '未安装',
                         '' if comtypes else 'pip install comtypes'))
    checks.append(_check('psutil（进程探测）', 'pass' if _module_available('psutil') else 'warn',
                         '已安装' if _module_available('psutil') else '未安装（不影响主流程）',
                         '' if _module_available('psutil') else 'pip install psutil'))

    exe = win_utils.find_foxmail_exe(cfg.get('foxmail_exe'))
    checks.append(_check('Foxmail 程序', 'pass' if exe else 'warn',
                         exe or '未探测到',
                         '' if exe else '请填写 Foxmail.exe 完整路径，否则无法自动启动'))

    windows = (win_utils.list_foxmail_windows('', class_keyword='TFox')
               + win_utils.list_foxmail_windows(cfg.get('window_title') or 'Foxmail',
                                                class_keyword='TApplication'))
    labels = [w['title'] or ('Foxmail 主界面' if 'TFoxMainFrm' in w['class'] else w['class'])
              for w in windows[:5]]
    checks.append(_check('Foxmail 窗口', 'pass' if windows else 'warn',
                         '已打开：%s' % '；'.join(labels) if windows else '未检测到',
                         '' if windows else '首次执行时会尝试自动启动，请确认已登录'))

    gate = evaluate_gate(config)
    gate_status = 'pass' if gate['allowed'] else 'warn'
    gate_detail = '用户空闲 %.1f 分钟（要求 %.1f 分钟），时间窗 %s' % (
        gate['idle_seconds'] / 60.0, gate['required_seconds'] / 60.0,
        '在范围内' if gate['in_window'] else '不在范围内')
    if force:
        gate_status = 'pass'
        gate_detail += '；本次强制运行'
    checks.append(_check('空闲/时间窗闸门', gate_status, gate_detail,
                         '' if gate['allowed'] else '；'.join(gate['reasons'])))

    checks.append(_check('管理员权限', 'pass' if win_utils.is_admin() else 'warn',
                         '是' if win_utils.is_admin() else '否',
                         '' if win_utils.is_admin() else '若 Foxmail 以管理员运行，请同样以管理员运行本工具，否则按键可能被拦截'))

    from_addr = str(config.get('from_addr') or '').strip()
    to_addrs = [a for a in (config.get('to_addrs') or []) if str(a).strip()]
    checks.append(_check('发件人/收件人', 'pass' if to_addrs else 'warn',
                         '发件人：%s；收件人：%d 个' % (from_addr or '未配置', len(to_addrs)),
                         '' if to_addrs else '请在邮件配置中填写收件人'))

    dry = bool(cfg.get('dry_run', True))
    checks.append(_check('执行模式', 'pass', '当前为试运行（dry_run）' if dry else '当前为真实发送',
                         '' if dry else '真实发送会操作鼠标键盘，请先在目标机试运行确认'))

    ok = not any(item['status'] == 'fail' for item in checks)
    return {'path': 'path2', 'ok': ok, 'checks': checks,
            'detected': {'foxmail_exe': exe, 'windows': windows, 'gate': gate}}
