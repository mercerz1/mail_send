# -*- coding: utf-8 -*-
"""桌面托盘常驻模式（系统托盘 + 浏览器页面）。

设计：
- 不再依赖 pywebview / pythonnet，规避打包后 Python.Runtime 加载失败；
- 托盘图标运行在独立子进程，主进程通过队列接收菜单命令；
- “显示/管理页面”统一用系统默认浏览器打开本机 Flask 页面；
- 托盘退出或异常退出时，主进程可恢复控制台并回退/结束，便于排查。
"""
import multiprocessing
import queue
import sys
import threading
import time
import traceback
import ctypes
import webbrowser

import audit

APP_NAME = '邮件发送工具'


def _print(text):
    """打包为无控制台程序时 stdout 可能为 None，打印失败不应影响流程。"""
    try:
        print(text)
    except Exception:
        pass


def _set_console_visible(visible):
    """打包运行时隐藏控制台窗口，避免用户误关控制台导致程序退出。"""
    if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
        return
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        hwnd = kernel32.GetConsoleWindow()
        if hwnd:
            user32.ShowWindow(hwnd, 5 if visible else 0)
    except Exception:
        pass


def _build_icon_image():
    """用 Pillow 动态生成托盘图标，避免额外资源文件。"""
    from PIL import Image, ImageDraw
    image = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((3, 3, 61, 61), radius=14, fill=(102, 126, 234, 255))
    draw.rectangle((14, 19, 50, 45), fill=(255, 255, 255, 255))
    draw.line((14, 19, 32, 34, 50, 19), fill=(102, 126, 234, 255), width=4)
    return image


def _tray_process(command_queue, stop_event):
    """子进程入口：运行 pystray 图标，菜单动作写入 command_queue。"""
    try:
        import pystray
    except Exception as exc:
        _print('[托盘] pystray 导入失败：%s' % exc)
        audit.log_event('desktop_tray', 'fail', event='tray_import_error', message=str(exc))
        return
    try:
        image = _build_icon_image()
    except Exception as exc:
        _print('[托盘] 图标生成失败：%s' % exc)
        audit.log_event('desktop_tray', 'fail', event='tray_icon_error', message=str(exc))
        return

    def send(command):
        try:
            command_queue.put(command)
        except Exception:
            pass

    menu = pystray.Menu(
        pystray.MenuItem('打开主页面', lambda icon, item: send('show'), default=True),
        pystray.MenuItem('打开管理页面', lambda icon, item: send('manage')),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem('退出应用', lambda icon, item: send('exit')),
    )
    icon = pystray.Icon('mail_sender_tray', image, APP_NAME, menu)

    def watch_stop():
        while not stop_event.is_set():
            time.sleep(0.25)
        try:
            icon.stop()
        except Exception:
            pass

    def setup(icon_obj):
        try:
            icon_obj.visible = True
        except Exception:
            pass
        threading.Thread(target=watch_stop, daemon=True).start()

    try:
        icon.run(setup=setup)
    except Exception as exc:
        _print('[托盘] 图标运行失败：%s' % exc)
        audit.log_event('desktop_tray', 'fail', event='tray_run_error', message=str(exc))
        try:
            traceback.print_exc()
        except Exception:
            pass


def _open_browser(url):
    try:
        return bool(webbrowser.open(url))
    except Exception as exc:
        audit.log_event('desktop_tray', 'fail', command='open_browser', message=str(exc))
        return False


def _handle_command(state, command, base_url):
    """执行托盘命令（浏览器模式）。独立成函数，便于单元测试。"""
    command = str(command or '').lower()
    audit.log_event('desktop_tray', 'success', command=command)
    target = base_url.rstrip('/') + ('/manage' if command == 'manage' else '/')
    if command in ('show', 'manage', 'toggle'):
        state['browser_opened'] = _open_browser(target)
    elif command == 'hide':
        # 浏览器模式没有可隐藏的应用窗口，保持页面不动
        audit.log_event('desktop_tray', 'success', command='hide',
                        message='浏览器模式无窗口可隐藏，命令已忽略')
    elif command == 'exit':
        state['exiting'] = True
    return command


def run(base_url, version, command_hook=None):
    """启动托盘 + 浏览器模式。

    返回 True 表示用户从托盘选择了“退出应用”，调用方应关闭服务；
    返回 False 表示托盘不可用/异常退出，由调用方回退为纯浏览器模式。
    """
    try:
        import pystray  # noqa: F401
    except Exception as exc:
        _print('[桌面] pystray 不可用：%s' % exc)
        return False
    try:
        import PIL  # noqa: F401
    except Exception as exc:
        _print('[桌面] Pillow 不可用：%s' % exc)
        return False

    ctx = multiprocessing.get_context('spawn')
    command_queue = ctx.Queue()
    stop_event = ctx.Event()
    if callable(command_hook):
        try:
            command_hook(lambda action: command_queue.put(action))
        except Exception:
            pass
    tray_proc = ctx.Process(target=_tray_process, args=(command_queue, stop_event), daemon=True)
    try:
        tray_proc.start()
    except Exception as exc:
        _print('[桌面] 托盘子进程启动失败：%s' % exc)
        audit.log_event('desktop_tray', 'fail', event='tray_start_error', message=str(exc))
        return False

    state = {'exiting': False, 'browser_opened': False}
    audit.log_event('desktop_tray', 'success', event='starting',
                    platform=sys.platform, version=version,
                    frozen=bool(getattr(sys, 'frozen', False)))
    _set_console_visible(False)
    _open_browser(base_url)
    started_at = time.time()
    tray_lost = False
    try:
        # 给托盘子进程一点初始化时间，再检查它是否存活
        for _ in range(8):
            if tray_proc.is_alive() or state['exiting']:
                break
            time.sleep(0.25)
        if not state['exiting'] and not tray_proc.is_alive():
            tray_lost = True
            audit.log_event('desktop_tray', 'fail', event='tray_not_running',
                            message='托盘子进程启动后立即退出')
        while not state['exiting'] and not tray_lost:
            try:
                command = command_queue.get(timeout=0.5)
            except queue.Empty:
                if not tray_proc.is_alive():
                    tray_lost = True
                    audit.log_event('desktop_tray', 'fail', event='tray_exited',
                                    message='托盘进程已退出')
                continue
            except Exception:
                time.sleep(0.2)
                continue
            _handle_command(state, command, base_url)
    except KeyboardInterrupt:
        state['exiting'] = True
    finally:
        stop_event.set()
        fallback_mode = bool(tray_lost or not state['exiting'])
        if callable(command_hook):
            try:
                if fallback_mode:
                    # 托盘已丢失：保留浏览器命令通道，页面仍可打开主/管理页。
                    def _browser_fallback(action):
                        action = str(action or '').lower()
                        if action == 'exit':
                            return
                        target = base_url.rstrip('/') + ('/manage' if action == 'manage' else '/')
                        _open_browser(target)
                    command_hook(_browser_fallback)
                else:
                    command_hook(None)
            except Exception:
                pass
        try:
            tray_proc.join(timeout=3)
        except Exception:
            pass
        if tray_proc.is_alive():
            try:
                tray_proc.terminate()
            except Exception:
                pass
        if fallback_mode:
            _set_console_visible(True)
            _print('⚠️ 托盘进程已退出，可继续在浏览器中使用；页面「退出程序」或 Ctrl+C 可结束服务')
        audit.log_event('desktop_tray', 'success', event='stopped',
                        normal=bool(state['exiting'] and not tray_lost),
                        elapsed=round(time.time() - started_at, 1),
                        tray_lost=tray_lost,
                        fallback=fallback_mode)
    return bool(state['exiting'] and not tray_lost)
