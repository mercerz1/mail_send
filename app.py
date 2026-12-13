# -*- coding: utf-8 -*-
"""邮件发送小工具（独立项目，端口 5100）

用途：从半成品文件夹（双文件夹检测文件夹）中选择携带指定厂别名称的 excel 文件，
生成邮件草稿（主题=文件名、正文含文件名、附件=excel 文件），用户可重新编辑
（删除附件、删除文件名）后由服务器通过 SMTP 发送。与实验室系统/QMS 相互独立。
"""
import os
import sys
import json
import copy
import time
import uuid
import shutil
import traceback
import threading
import webbrowser
from datetime import datetime


def _program_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _ensure_std_streams():
    """windowed 打包时 stdout/stderr 为 None，重定向到 logs/console.log。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    try:
        folder = os.path.join(_program_dir(), 'logs')
        os.makedirs(folder, exist_ok=True)
        stream = open(os.path.join(folder, 'console.log'), 'a', encoding='utf-8', buffering=1)
    except Exception:
        try:
            stream = open(os.devnull, 'w', encoding='utf-8')
        except Exception:
            stream = None
    if stream is not None:
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream


_ensure_std_streams()

if sys.platform == 'win32':
    try:
        if sys.stdout is not None:
            sys.stdout.reconfigure(encoding='utf-8')
        if sys.stderr is not None:
            sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass


def _write_crash_log(exc_type, exc_value, exc_tb):
    """把未捕获异常写入 logs/crash.log，避免双击启动时闪退无迹可查。"""
    try:
        folder = os.path.join(_program_dir(), 'logs')
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, 'crash.log'), 'a', encoding='utf-8') as handle:
            handle.write('\n[%s] %s\n' % (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), exc_type.__name__))
            traceback.print_exception(exc_type, exc_value, exc_tb, file=handle)
    except Exception:
        pass


def _global_excepthook(exc_type, exc_value, exc_tb):
    _write_crash_log(exc_type, exc_value, exc_tb)
    try:
        if getattr(sys, 'frozen', False) and sys.platform == 'win32':
            import ctypes
            text = '程序发生未处理错误：%s\n\n详细信息已写入 logs\\crash.log' % exc_value
            ctypes.windll.user32.MessageBoxW(None, text, '邮件发送工具', 0x10)
    except Exception:
        pass
    sys.__excepthook__(exc_type, exc_value, exc_tb)


def _thread_excepthook(args):
    if args.exc_type is SystemExit:
        return
    _write_crash_log(args.exc_type, args.exc_value, args.exc_traceback)


sys.excepthook = _global_excepthook
try:
    threading.excepthook = _thread_excepthook
except Exception:
    pass


from flask import Flask, request, jsonify, send_from_directory, send_file, g
import mailer
import win_utils
import path1_eml
import path2_gui
import preflight
import audit
import contacts_store
import secret_store
import sent_store
import foxmail_sync
import file_types
import bounce_check
import file_organizer
import recipient_check

VERSION = '1.4.0'

DEFAULT_PATHS = {
    'path1': {
        'enabled': True,
        'eml_dir': '',
        'delivery': 'auto',
        'outbox_dir': '',
        'foxmail_exe': '',
        'trigger_key': 'F4',
        'trigger_wait_seconds': 5,
        'window_title': 'Foxmail',
    },
    'path2': {
        'enabled': True,
        'engine': 'keyboard',
        'require_idle': True,
        'idle_minutes': 10,
        'window_start': '',
        'window_end': '',
        'dry_run': True,
        'window_title': 'Foxmail',
        'compose_title': '写邮件|新邮件|Compose',
        'compose_hotkey': 'ctrl+n',
        'compose_wait': 4.0,
        'run_timeout': 180,
        'subject_tabs': 1,
        'body_tabs': 1,
        'body_wait': 8.0,
        'body_click_fallback': True,
        'body_automation_ids': '',
        'attach_via_clipboard': True,
        'fill_full_info': True,
        'send_hotkey': 'ctrl+enter',
        'post_send_confirm': True,
        'confirm_hotkey': 'enter',
        'send_wait': 1.5,
        'step_delay_ms': 300,
        'launch_wait': 20,
        'foxmail_exe': '',
        'auto_fallback': True,
        'fallback_require_idle': True,
    },
}

DEFAULT_CONFIG = {
    'smtp_server': 'smtp.example.com',
    'smtp_port': 465,
    'smtp_ssl': True,
    'smtp_starttls': False,
    'smtp_user': '',
    'smtp_password': '',
    'smtp_timeout': 30,
    'from_addr': '',
    'to_addrs': [],
    'semi_folder': '',
    'body_template': '请查收附件：{filename}',
    'disable_body_template': False,
    'fill_full_info': True,
    # SMTP 直发后把同一封邮件 APPEND 到 IMAP 已发送，Foxmail 客户端会自动同步显示。
    'foxmail_sync': True,
    'foxmail_imap_host': '',
    'foxmail_imap_port': 993,
    'foxmail_imap_ssl': True,
    'foxmail_imap_folder': '',
    'foxmail_imap_timeout': 15,
    # 发送前检查收件域名是否存在（不存在时立即提示该地址无效，不阻塞发送）。
    'recipient_check': True,
    # 发送后由后台线程观察发件邮箱 INBOX 中的异步退信（DSN），不阻塞发送。
    'bounce_check': True,
    'bounce_imap_host': '',
    'bounce_imap_port': 993,
    'bounce_imap_ssl': True,
    'bounce_imap_folder': 'INBOX',
    'bounce_imap_timeout': 10,
    'bounce_monitor_seconds': 300,
    'bounce_monitor_interval': 30,
    'server_port': 5100,
    'paths': DEFAULT_PATHS,
}

EXCEL_EXTS = ('.xlsx', '.xls')

# 配置文件状态：启动时读取失败/容错时用于页面提示
CONFIG_FILE = ''
CONFIG_LOAD_ERROR = ''
CONFIG_BACKUP = ''
CONFIG_MTIME = 0.0
_CONFIG_LOCK = threading.Lock()
PLACEHOLDER_SMTP_SERVERS = {'smtp.example.com', 'example.com'}


def get_app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_resource_path(relative_path):
    """资源文件路径：优先程序目录（允许外部覆盖编辑），打包后回退 _MEIPASS。"""
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        candidate = os.path.join(exe_dir, relative_path)
        if os.path.exists(candidate):
            return candidate
        return os.path.join(getattr(sys, '_MEIPASS', exe_dir), relative_path)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), relative_path)


app = Flask(__name__,
            static_folder=get_resource_path('static'),
            static_url_path='/static')
app.config['JSON_AS_ASCII'] = False


def deep_merge(base, extra):
    """递归合并字典；extra 中的值优先，缺失键保留 base。"""
    result = dict(base or {})
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def normalize_paths(config):
    """补齐路径一/路径二默认值并做类型归一化（路径三已移除）。"""
    paths = config.get('paths') if isinstance(config.get('paths'), dict) else {}
    merged = {}
    for name, defaults in DEFAULT_PATHS.items():
        merged[name] = deep_merge(defaults, paths.get(name) or {})
    config['paths'] = merged

    path1 = merged['path1']
    eml_dir = str(path1.get('eml_dir') or '').strip()
    path1['eml_dir'] = os.path.abspath(eml_dir) if eml_dir else os.path.join(get_app_dir(), 'outbox_eml')
    try:
        path1['trigger_wait_seconds'] = float(path1.get('trigger_wait_seconds') or 5)
    except Exception:
        path1['trigger_wait_seconds'] = 5.0
    path1['delivery'] = str(path1.get('delivery') or 'auto').lower()

    path2 = merged['path2']
    try:
        path2['idle_minutes'] = float(path2.get('idle_minutes') or 0)
    except Exception:
        path2['idle_minutes'] = 10.0
    for key in ('subject_tabs', 'body_tabs'):
        try:
            path2[key] = int(path2.get(key) or 0)
        except Exception:
            path2[key] = 1
    for key in ('dry_run', 'require_idle', 'attach_via_clipboard',
                'fill_full_info', 'post_send_confirm', 'body_click_fallback',
                'auto_fallback', 'fallback_require_idle'):
        path2[key] = bool(path2.get(key))
    for key in ('compose_wait', 'body_wait', 'send_wait', 'launch_wait', 'step_delay_ms'):
        try:
            path2[key] = float(path2.get(key) or 0)
        except Exception:
            path2[key] = 0
    try:
        path2['run_timeout'] = max(30.0, float(path2.get('run_timeout') or 180))
    except Exception:
        path2['run_timeout'] = 180.0
    path2['engine'] = str(path2.get('engine') or 'keyboard').lower()
    return config


def normalize_smtp(config):
    """统一归一化主 SMTP 配置（页面保存与启动加载共用）。"""
    if not isinstance(config.get('to_addrs'), list):
        config['to_addrs'] = []
    valid_to, _ = contacts_store.normalize_emails(config['to_addrs'])
    config['to_addrs'] = valid_to
    config['from_addr'] = str(config.get('from_addr') or '').strip()
    config['smtp_server'] = str(config.get('smtp_server') or '').strip()
    config['smtp_user'] = str(config.get('smtp_user') or '').strip()
    try:
        config['smtp_port'] = int(config.get('smtp_port') or 465)
    except Exception:
        config['smtp_port'] = 465
    config['smtp_ssl'] = bool(config.get('smtp_ssl', True))
    config['smtp_starttls'] = bool(config.get('smtp_starttls', False)) and not config['smtp_ssl']
    try:
        config['smtp_timeout'] = float(config.get('smtp_timeout') or 30)
    except Exception:
        config['smtp_timeout'] = 30.0
    config['disable_body_template'] = bool(config.get('disable_body_template', False))
    config['fill_full_info'] = bool(config.get('fill_full_info', True))
    config['foxmail_sync'] = bool(config.get('foxmail_sync', True))
    config['foxmail_imap_host'] = str(config.get('foxmail_imap_host') or '').strip()
    config['foxmail_imap_folder'] = str(config.get('foxmail_imap_folder') or '').strip()
    config['foxmail_imap_ssl'] = bool(config.get('foxmail_imap_ssl', True))
    try:
        config['foxmail_imap_port'] = int(config.get('foxmail_imap_port') or 993)
    except Exception:
        config['foxmail_imap_port'] = 993
    try:
        config['foxmail_imap_timeout'] = float(config.get('foxmail_imap_timeout') or 15)
    except Exception:
        config['foxmail_imap_timeout'] = 15.0
    config['recipient_check'] = bool(config.get('recipient_check', True))
    config['bounce_check'] = bool(config.get('bounce_check', True))
    config['bounce_imap_host'] = str(config.get('bounce_imap_host') or '').strip()
    config['bounce_imap_folder'] = str(config.get('bounce_imap_folder') or 'INBOX').strip() or 'INBOX'
    config['bounce_imap_ssl'] = bool(config.get('bounce_imap_ssl', True))
    try:
        config['bounce_imap_port'] = int(config.get('bounce_imap_port') or 993)
    except Exception:
        config['bounce_imap_port'] = 993
    try:
        config['bounce_imap_timeout'] = float(config.get('bounce_imap_timeout') or 10)
    except Exception:
        config['bounce_imap_timeout'] = 10.0
    try:
        config['bounce_monitor_seconds'] = float(config.get('bounce_monitor_seconds', 300) or 0)
    except Exception:
        config['bounce_monitor_seconds'] = 300.0
    try:
        config['bounce_monitor_interval'] = float(config.get('bounce_monitor_interval', 30) or 0)
    except Exception:
        config['bounce_monitor_interval'] = 30.0
    return config


def _atomic_write_json(path, data):
    """原子写入 JSON：先写临时文件，再替换目标，避免中断产生半截文件。"""
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, path)


def _backup_corrupt_config(path):
    """备份无法解析的配置文件，返回备份路径（失败返回空串）。"""
    try:
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        target = os.path.join(os.path.dirname(path), 'config.corrupt-%s.json' % stamp)
        shutil.copy2(path, target)
        return target
    except Exception:
        return ''


def public_config(config=None):
    """对外返回配置：隐藏 SMTP 密码明文。"""
    cfg = copy.deepcopy(config if config is not None else CONFIG)
    password = cfg.get('smtp_password') or ''
    cfg['smtp_password'] = '******' if password else ''
    cfg['smtp_password_present'] = bool(password)
    return cfg


def load_config():
    """读 config.json 并与默认配置合并；semi_folder 规范化（存在才保留）。"""
    global CONFIG_FILE, CONFIG_LOAD_ERROR, CONFIG_BACKUP, CONFIG_MTIME
    # 每次重新读取都先清空历史告警；文件恢复正常后页面横幅应随之消失
    CONFIG_LOAD_ERROR = ''
    CONFIG_BACKUP = ''
    config = copy.deepcopy(DEFAULT_CONFIG)
    config_file = os.path.join(get_app_dir(), 'config.json')
    if not os.path.exists(config_file) and getattr(sys, 'frozen', False):
        candidate = os.path.join(getattr(sys, '_MEIPASS', ''), 'config.json')
        if candidate and os.path.exists(candidate):
            config_file = candidate
    CONFIG_FILE = config_file
    try:
        CONFIG_MTIME = os.path.getmtime(config_file) if os.path.exists(config_file) else 0.0
    except Exception:
        CONFIG_MTIME = 0.0
    if os.path.exists(config_file):
        external = None
        try:
            with open(config_file, 'r', encoding='utf-8-sig') as handle:
                raw = handle.read()
            try:
                external = json.loads(raw)
            except Exception as strict_error:
                # 常见于手工编辑/外部工具写入：字符串里带未转义换行等控制字符。
                # strict=False 允许字符串内出现控制字符，尽量保留用户配置。
                try:
                    external = json.loads(raw, strict=False)
                    CONFIG_BACKUP = _backup_corrupt_config(config_file)
                    CONFIG_LOAD_ERROR = (
                        '配置文件包含非法控制字符，已按容错模式读取；原文件已备份为：%s'
                        % (CONFIG_BACKUP or '（备份失败）'))
                    print('[邮件工具] %s（原始错误：%s）' % (CONFIG_LOAD_ERROR, strict_error))
                except Exception as tolerant_error:
                    CONFIG_BACKUP = _backup_corrupt_config(config_file)
                    CONFIG_LOAD_ERROR = (
                        '配置文件无法解析（%s），已使用默认配置；原文件已备份为：%s'
                        % (tolerant_error, CONFIG_BACKUP or '（备份失败）'))
                    print('[邮件工具] %s' % CONFIG_LOAD_ERROR)
                    external = None
        except Exception as e:
            CONFIG_LOAD_ERROR = '配置文件读取失败：%s' % e
            print('[邮件工具] %s' % CONFIG_LOAD_ERROR)
            external = None
        if external is not None:
            config = deep_merge(config, external)
    if config.get('to_addrs') is None:
        config['to_addrs'] = []
    normalize_smtp(config)
    # config.json 中的 SMTP 密码优先按 DPAPI 密文保存；旧明文配置继续兼容。
    try:
        stored_password = config.get('smtp_password') or ''
        if secret_store.is_protected(stored_password):
            plain_password = secret_store.unprotect(stored_password)
            config['smtp_password'] = plain_password
            if not plain_password:
                print('[邮件工具] SMTP 密码无法解密（配置可能来自其他 Windows 用户或电脑），请重新填写')
    except Exception as exc:
        print('[邮件工具] SMTP 密码解密异常：%s' % exc)
    semi = str(config.get('semi_folder') or '')
    if semi and not os.path.isdir(semi):
        print(f'[邮件工具] 半成品文件夹不存在，已忽略: {semi}')
        semi = ''
    config['semi_folder'] = semi
    try:
        config['server_port'] = int(config.get('server_port', 5100))
    except Exception:
        config['server_port'] = 5100
    return normalize_paths(config)


CONFIG = load_config()


def _reload_config_if_changed():
    """配置文件被外部修改后自动重载，避免必须重启程序。

    只比较 mtime，开销小；重载后原地更新 CONFIG，保持其他模块的引用有效。
    """
    global CONFIG_MTIME
    try:
        if not CONFIG_FILE or not os.path.exists(CONFIG_FILE):
            return False
        mtime = os.path.getmtime(CONFIG_FILE)
        if mtime <= CONFIG_MTIME:
            return False
        with _CONFIG_LOCK:
            mtime = os.path.getmtime(CONFIG_FILE)
            if mtime <= CONFIG_MTIME:
                return False
            fresh = load_config()
            # 文件正在被写入时可能读到半截内容；此时保留当前内存配置，
            # 等下一次请求（mtime 仍未记录）再重试，避免瞬时回退默认值。
            if CONFIG_LOAD_ERROR and not CONFIG_LOAD_ERROR.startswith('配置文件包含非法控制字符'):
                # 记录该 mtime，避免同一份坏文件在每个请求上重复备份；文件再次变化时会重试
                CONFIG_MTIME = mtime
                return False
            CONFIG.clear()
            CONFIG.update(fresh)
            CONFIG_MTIME = mtime
            audit.log_event('config_reload', 'success',
                            message='检测到 config.json 被外部修改，已自动重载',
                            config_file=CONFIG_FILE)
            return True
    except Exception as exc:
        try:
            audit.log_event('config_reload', 'fail', message=str(exc))
        except Exception:
            pass
        return False


try:
    contacts_store.ensure_file()
except Exception as exc:
    print(f'[邮件工具] 通讯录数据文件初始化失败：{exc}')


def audit_log(action, status='success', **fields):
    """业务日志入口：自动附加请求 ID 与来源 IP。"""
    try:
        fields.setdefault('ip', request.remote_addr)
        fields.setdefault('request_id', getattr(g, 'request_id', None))
    except Exception:
        pass
    return audit.log_event(action, status, **fields)


@app.before_request
def _before_request():
    g.request_id = uuid.uuid4().hex[:12]
    g.start_time = time.time()
    if request.path.startswith('/api/'):
        _reload_config_if_changed()


@app.after_request
def _after_request(response):
    """记录所有 /api/ 请求，便于按时间线定位问题。"""
    try:
        if request.path.startswith('/api/'):
            # API 响应禁止浏览器缓存，确保手工修改配置/通讯录后刷新页面即可见
            response.headers['Cache-Control'] = 'no-store'
            log_path = request.path
            if request.query_string:
                log_path += '?' + request.query_string.decode('utf-8', 'replace')
            audit.log_event(
                'api_request',
                'success' if response.status_code < 400 else 'fail',
                request_id=getattr(g, 'request_id', None),
                method=request.method,
                path=log_path,
                http_status=response.status_code,
                ms=round((time.time() - getattr(g, 'start_time', time.time())) * 1000, 1),
                ip=request.remote_addr,
            )
    except Exception:
        pass
    return response


def smtp_summary(config=None):
    """对外暴露的 SMTP 参数摘要（不含密码），用于状态页与排查。"""
    cfg = mailer.smtp_config(config or CONFIG)
    return {key: cfg[key] for key in (
        'smtp_server', 'smtp_port', 'smtp_ssl', 'smtp_starttls',
        'smtp_user', 'from_addr', 'smtp_timeout',
    )}


def resolve_recipients(data):
    """按厂区与文件类型解析收件人/抄送；未选厂区时回退全局收件人。"""
    data = data or {}
    factory = str(data.get('factory') or '').strip()
    file_name = str(data.get('attachment') or data.get('file')
                    or data.get('file_name') or '').strip()
    file_type = file_types.detect_file_type(file_name) if file_name else ''
    if not file_type:
        file_type = str(data.get('file_type') or '').strip().lower()
    return contacts_store.resolve_lists(
        factory, CONFIG.get('to_addrs'), file_type=file_type)


def apply_recipients(draft, data):
    """把厂区名单写入草稿，返回解析结果。"""
    lists = resolve_recipients(data)
    draft['factory'] = lists.get('factory') or str((data or {}).get('factory') or '').strip()
    draft['to_addrs'] = lists.get('to') or []
    draft['cc_addrs'] = lists.get('cc') or []
    draft['to_entries'] = lists.get('to_entries') or []
    draft['cc_entries'] = lists.get('cc_entries') or []
    draft['recipient_source'] = lists.get('source')
    draft['recipient_factory'] = lists.get('recipient_factory') or draft['factory']
    draft['file_type'] = lists.get('file_type') or ''
    draft['type_routed'] = bool(lists.get('type_routed'))
    return lists


FALLBACK_CATEGORIES = {'connect', 'auth', 'sender', 'config'}


def _invalid_detail(items):
    return '；'.join('%s（%s）' % (item.get('email'),
                                  item.get('message_cn') or '地址无效')
                    for item in items or [])


def _merge_invalid_recipients(result, invalid_recipients):
    """把发送前判定无效的收件人并入结果，并让提示文案点名邮箱。"""
    if not invalid_recipients:
        return result
    existing = {str(item.get('email') or '').lower()
                for item in (result.get('failed_recipients') or [])}
    merged = list(result.get('failed_recipients') or [])
    for item in invalid_recipients:
        email = str(item.get('email') or '').strip()
        if not email or email.lower() in existing:
            continue
        existing.add(email.lower())
        merged.append(item)
    result['failed_recipients'] = merged
    base = result.get('message') or ''
    if '以下收件人邮箱无效' in base:
        return result
    details = _invalid_detail(invalid_recipients)
    result['message'] = ('%s；以下收件人邮箱无效，未发送：%s' % (base, details)
                         if base else '以下收件人邮箱无效，未发送：%s' % details)
    return result


def _record_send_store(draft, result, mode):
    """成功/部分成功时写入已发送文件指纹；失败不写入。"""
    if not result.get('success') and result.get('status') != 'partial':
        return
    attachment_paths = [p for p in (draft.get('attachments') or []) if p]
    file_path = attachment_paths[0] if attachment_paths else ''
    try:
        record = sent_store.mark_sent(
            file_path, draft.get('factory', ''),
            draft.get('to_addrs') or [], draft.get('cc_addrs') or [],
            draft.get('subject', ''), draft.get('body', ''),
            draft.get('body_html', ''), mode,
            status=result.get('status') or 'success',
            message=result.get('message', ''),
            failures=result.get('failed_recipients') or [],
        )
        result['sent_id'] = record.get('sent_id', '')
        result['file_fingerprint'] = record.get('fingerprint', '')
    except Exception:
        pass


_MONITOR_LOCK = threading.Lock()
_MONITOR_ACTIVE = set()


def _start_bounce_monitor(config, sent_id, recipients, since_ts):
    """发送后异步监控退信（daemon 线程），完全不阻塞发送请求。

    与已发送文件记录联动：发现退信时把记录改为 partial/failed 并追加
    退信原因，前端可轮询 /api/sent/status 得到最新状态。
    """
    sent_id = str(sent_id or '')
    recipients = [str(item).strip() for item in (recipients or []) if str(item).strip()]
    if not sent_id or not recipients:
        return False
    with _MONITOR_LOCK:
        if sent_id in _MONITOR_ACTIVE:
            return False
        _MONITOR_ACTIVE.add(sent_id)

    def on_failures(failures):
        try:
            sent_store.apply_bounce_failures(sent_id, failures)
        except Exception:
            pass
        try:
            audit_log(
                'bounce_detected', status='warning', sent_id=sent_id,
                recipients=[str(item.get('email') or '') for item in failures],
            )
        except Exception:
            pass

    def runner():
        try:
            bounce_check.monitor_bounces(
                config, recipients, since_ts=since_ts,
                on_failures=on_failures,
            )
        except Exception:
            pass
        finally:
            with _MONITOR_LOCK:
                _MONITOR_ACTIVE.discard(sent_id)

    thread = threading.Thread(target=runner, daemon=True,
                              name='bounce-monitor-%s' % sent_id)
    thread.start()
    return True


def send_with_fallback(draft, allow_fallback=True, record=True):
    """主 SMTP 发送；整体失败且属于连接/认证/发件人/配置问题时降级路径二。"""
    to_addrs = list(draft.get('to_addrs') or [])
    cc_addrs = list(draft.get('cc_addrs') or [])
    full_info = bool(CONFIG.get('fill_full_info', True))
    sent_at = time.time()
    # 发送前收件人校验（参考 Foxmail/Outlook）：域名不存在时立即标记无效，
    # 不把邮件交给服务器后干等异步退信，也不会拖慢正常发送。
    invalid_recipients = []
    if bool(CONFIG.get('recipient_check', False)) and (to_addrs or cc_addrs):
        try:
            check = recipient_check.check_recipients(to_addrs + cc_addrs)
        except Exception:
            # 校验器自身故障时放行，绝不因 DNS 模块异常阻断正常发送
            check = {}
        invalid_recipients = list(check.get('invalid') or [])
        if invalid_recipients:
            valid_set = {str(item).strip().lower()
                         for item in (check.get('valid') or [])}
            to_addrs = [addr for addr in to_addrs
                        if str(addr).strip().lower() in valid_set]
            cc_addrs = [addr for addr in cc_addrs
                        if str(addr).strip().lower() in valid_set]
            if full_info:
                draft = dict(draft)
                draft['to_entries'] = recipient_check.filter_entries(
                    draft.get('to_entries') or [], valid_set)
                draft['cc_entries'] = recipient_check.filter_entries(
                    draft.get('cc_entries') or [], valid_set)
            if not to_addrs and not cc_addrs:
                return {
                    'success': False, 'status': 'failed', 'delivered_count': 0,
                    'failed_recipients': invalid_recipients,
                    'mode': 'smtp', 'primary_error': '',
                    'message': '以下收件人邮箱无效，邮件未发送：%s'
                               % _invalid_detail(invalid_recipients),
                }
    smtp_result = mailer.send_mail(
        mailer.smtp_config(CONFIG), to_addrs,
        draft.get('subject', ''), draft.get('body', ''),
        draft.get('attachments') or [], cc_addrs=cc_addrs,
        body_html=draft.get('body_html') or None,
        to_entries=(draft.get('to_entries') or None) if full_info else None,
        cc_entries=(draft.get('cc_entries') or None) if full_info else None,
        capture_raw=bool(CONFIG.get('foxmail_sync', True)),
    )
    result = dict(smtp_result)
    # 邮件原文仅用于服务端 IMAP 同步，绝不返回给前端。
    raw_message = result.pop('raw_message', None)
    result.setdefault('status', 'success' if result.get('success') else 'failed')
    result.setdefault('delivered_count', 0)
    result.setdefault('failed_recipients', [])
    result['mode'] = 'smtp'
    result['primary_error'] = ''
    delivered = bool(result.get('success')) or result.get('status') == 'partial'
    if delivered and invalid_recipients:
        _merge_invalid_recipients(result, invalid_recipients)
        result['status'] = 'partial'
    if record and delivered:
        _record_send_store(draft, result, 'smtp')
    if delivered:
        if raw_message:
            try:
                result['foxmail_sync'] = foxmail_sync.sync_sent(CONFIG, raw_message)
            except Exception as exc:
                result['foxmail_sync'] = {
                    'attempted': True, 'success': False, 'skipped': False,
                    'message': 'IMAP 已发送同步失败：%s' % exc,
                }
        # 异步退信监控：daemon 线程后台观察 INBOX，不阻塞本次响应。
        if result.get('sent_id') and bool(CONFIG.get('bounce_check', False)):
            _start_bounce_monitor(CONFIG, result['sent_id'],
                                  to_addrs + cc_addrs, sent_at)
        return result

    # SMTP 整体失败：先记录主错误与 SMTP 失败类别，再并入无效收件人。
    # 降级判断只看 SMTP 侧类别，发送前判定的无效地址不应阻止有效地址降级。
    primary_error = result.get('message', '')
    categories = {str(item.get('category') or '')
                  for item in (result.get('failed_recipients') or [])}
    _merge_invalid_recipients(result, invalid_recipients)
    result['primary_error'] = primary_error
    path2_cfg = ((CONFIG.get('paths') or {}).get('path2') or {})
    reasons = []
    if not allow_fallback:
        reasons.append('自动降级已关闭')
    elif not bool(path2_cfg.get('auto_fallback', True)):
        reasons.append('备用路径自动降级已关闭')
    elif not bool(path2_cfg.get('enabled', True)):
        reasons.append('备用路径未启用')
    elif bool(path2_cfg.get('dry_run', True)):
        reasons.append('备用路径处于试运行（dry_run），未自动发送')
    elif int(result.get('delivered_count') or 0) > 0:
        reasons.append('已有收件人送达，未触发备用路径')
    elif categories and not categories.issubset(FALLBACK_CATEGORIES):
        reasons.append('失败原因为收件人级错误，未触发备用路径')
    else:
        if bool(path2_cfg.get('fallback_require_idle', True)):
            gate = path2_gui.evaluate_gate(CONFIG)
            if not gate.get('allowed'):
                reasons.append('备用路径空闲/时间窗闸门未通过：%s'
                               % '；'.join(gate.get('reasons') or []))
    if reasons:
        result['fallback_blocked'] = reasons
        if any('试运行' in item for item in reasons):
            result['message'] = '%s；%s' % (primary_error, '；'.join(reasons))
        _merge_invalid_recipients(result, invalid_recipients)
        return result

    gui_draft = dict(draft)
    # GUI 路径只操作一个收件人输入框，将抄送合并进收件人
    gui_draft['to_addrs'] = to_addrs + cc_addrs
    gui_draft['to_entries'] = list(draft.get('to_entries') or []) + \
        list(draft.get('cc_entries') or [])
    fallback = path2_gui.run(gui_draft, CONFIG, force=False, dry_run=False)
    result['fallback_attempted'] = True
    result['fallback_message'] = fallback.get('message', '')
    result['fallback_log'] = fallback.get('log') or []
    if fallback.get('success'):
        result['success'] = True
        result['status'] = 'success'
        result['mode'] = 'path2_fallback'
        result['delivered_count'] = len(gui_draft['to_addrs'])
        result['failed_recipients'] = []
        result['message'] = ('SMTP 发送失败（%s），已通过 Foxmail 备用路径发送成功'
                             % primary_error)
        if invalid_recipients:
            _merge_invalid_recipients(result, invalid_recipients)
            result['status'] = 'partial'
        if record:
            _record_send_store(draft, result, 'path2_fallback')
        if result.get('sent_id') and bool(CONFIG.get('bounce_check', False)):
            _start_bounce_monitor(CONFIG, result['sent_id'],
                                  to_addrs + cc_addrs, sent_at)
    else:
        result['message'] = '%s；备用路径发送失败：%s' % (
            primary_error, fallback.get('message') or '未返回失败原因')
        _merge_invalid_recipients(result, invalid_recipients)
    return result


def list_factory_files(folder, factory):
    """半成品文件夹下文件名含厂别（忽略大小写）的 excel 文件，按 mtime 新→旧。"""
    if not folder or not os.path.isdir(folder):
        return []
    factory_upper = (factory or '').strip().upper()
    files = []
    for name in sorted(os.listdir(folder)):
        fp = os.path.join(folder, name)
        if not os.path.isfile(fp) or not name.lower().endswith(EXCEL_EXTS):
            continue
        if factory_upper and factory_upper not in name.upper():
            continue
        try:
            st = os.stat(fp)
            file_type = file_types.detect_file_type(name)
            files.append({'name': name, 'size': st.st_size,
                          'mtime': datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
                          'file_type': file_type,
                          'file_type_label': file_types.file_type_label(file_type)})
        except Exception:
            continue
    files.sort(key=lambda f: f['mtime'], reverse=True)
    return files


def safe_attachment_path(folder, name):
    """校验附件名：必须是 folder 内的 excel 文件（拒绝路径穿越/绝对路径/非 excel/不存在）。"""
    if not folder or not name:
        return None
    name = str(name).strip()
    if not name.lower().endswith(EXCEL_EXTS):
        return None
    folder_abs = os.path.abspath(folder)
    fp = os.path.abspath(os.path.join(folder_abs, name))
    if os.path.commonpath([folder_abs, fp]) != folder_abs:
        return None
    if not os.path.isfile(fp):
        return None
    return fp


def resolve_draft(data, allow_empty=False):
    """把前端草稿（主题/正文/附件名）解析为路径安全的草稿对象。"""
    data = data or {}
    subject = str(data.get('subject', '')).strip()
    body = str(data.get('body', '')).strip()
    body_html = str(data.get('body_html', '')).strip()
    if len(body_html.encode('utf-8')) > 2 * 1024 * 1024:
        return None, '富文本正文过大（超过 2 MB），请精简后重试'
    attachment_name = str(data.get('attachment', '')).strip()
    if not allow_empty and not subject and not body and not attachment_name:
        return None, '邮件主题、正文、附件均为空，无可使用内容'
    attachments = []
    if attachment_name:
        fp = safe_attachment_path(CONFIG.get('semi_folder', ''), attachment_name)
        if not fp:
            return None, f'附件无效（必须在半成品文件夹内且为 excel 文件）：{attachment_name}'
        attachments = [fp]
    return {'subject': subject, 'body': body, 'body_html': body_html,
            'attachment': attachment_name, 'attachments': attachments}, None


def resolve_eml(name):
    """校验 EML 文件名：必须位于路径一的 EML 输出目录内。"""
    name = str(name or '').strip()
    if not name:
        return None
    eml_dir = os.path.abspath(CONFIG.get('paths', {}).get('path1', {}).get('eml_dir', ''))
    base = os.path.basename(name)
    if not eml_dir or not base.lower().endswith('.eml'):
        return None
    fp = os.path.abspath(os.path.join(eml_dir, base))
    if os.path.commonpath([eml_dir, fp]) != eml_dir:
        return None
    return fp if os.path.isfile(fp) else None


@app.route('/')
def index():
    return send_from_directory(get_resource_path('static'), 'index.html')


@app.route('/manage')
def manage_page():
    """锚点管理页：厂区名单、通讯录、操作日志、已发送记录。"""
    return send_from_directory(get_resource_path('static'), 'manage.html')


@app.route('/path2')
def path2_page():
    """备用发送路径独立页：路径二（Foxmail GUI）配置、探测与执行。"""
    return send_from_directory(get_resource_path('static'), 'path2.html')


@app.route('/api/config', methods=['GET'])
def api_get_config():
    return jsonify({'success': True, 'config': public_config(), 'version': VERSION,
                    'config_file': CONFIG_FILE,
                    'config_error': CONFIG_LOAD_ERROR, 'config_backup': CONFIG_BACKUP})


@app.route('/api/config', methods=['POST'])
def api_save_config():
    """保存配置：只更新提交的字段，其余保留；写入程序目录 config.json。"""
    global CONFIG_FILE, CONFIG_LOAD_ERROR, CONFIG_BACKUP, CONFIG_MTIME
    data = request.get_json(silent=True) or {}
    changed = []
    for key in ['smtp_server', 'smtp_port', 'smtp_ssl', 'smtp_starttls', 'smtp_timeout',
                'smtp_user', 'smtp_password', 'from_addr', 'to_addrs',
                'semi_folder', 'body_template', 'disable_body_template',
                'fill_full_info', 'foxmail_sync', 'foxmail_imap_host',
                'foxmail_imap_port', 'foxmail_imap_ssl', 'foxmail_imap_folder',
                'foxmail_imap_timeout', 'recipient_check', 'bounce_check',
                'bounce_imap_host', 'bounce_imap_port', 'bounce_imap_ssl',
                'bounce_imap_folder', 'bounce_imap_timeout',
                'bounce_monitor_seconds', 'bounce_monitor_interval']:
        if key in data:
            if key == 'smtp_password' and data[key] == '******':
                continue  # 页面回传的脱敏占位符，保留原密码
            CONFIG[key] = data[key]
            changed.append(key if key != 'smtp_password' else 'smtp_password(已隐藏)')
    if isinstance(data.get('paths'), dict):
        CONFIG['paths'] = deep_merge(CONFIG.get('paths') or {}, data['paths'])
        changed.append('paths')
    normalize_smtp(CONFIG)
    normalize_paths(CONFIG)
    try:
        saved_path = os.path.join(get_app_dir(), 'config.json')
        to_save = copy.deepcopy(CONFIG)
        # 落盘时加密密码；内存中的 CONFIG 仍保留明文供 SMTP 登录使用。
        to_save['smtp_password'] = secret_store.protect(to_save.get('smtp_password') or '')
        _atomic_write_json(saved_path, to_save)
        CONFIG_FILE = saved_path
        CONFIG_MTIME = os.path.getmtime(saved_path)
    except Exception as e:
        audit_log('config_save', 'fail', changed=changed, message=str(e))
        return jsonify({'success': False, 'message': f'配置保存失败：{e}'}), 500
    CONFIG_LOAD_ERROR = ''
    CONFIG_BACKUP = ''
    audit_log('config_save', 'success', changed=changed,
              smtp_server=CONFIG.get('smtp_server'), smtp_port=CONFIG.get('smtp_port'),
              smtp_ssl=CONFIG.get('smtp_ssl'), smtp_starttls=CONFIG.get('smtp_starttls'))
    return jsonify({'success': True, 'message': '配置已保存', 'config': public_config()})


@app.route('/favicon.ico')
def favicon():
    """避免浏览器反复记录 favicon 404。"""
    return ('', 204)


@app.route('/api/files', methods=['GET'])
def api_files():
    factory = request.args.get('factory', '')
    semi_folder = CONFIG.get('semi_folder', '')
    files = list_factory_files(semi_folder, factory)
    sent_map = {}
    for record in sent_store.list_records(limit=5000):
        fingerprint = record.get('fingerprint') or ''
        if fingerprint and record.get('status') == 'success' and fingerprint not in sent_map:
            sent_map[fingerprint] = record.get('sent_id', '')
    for item in files:
        item['matched_factory'] = contacts_store.match_factory(item['name'])
        fingerprint = sent_store.fingerprint_file(os.path.join(semi_folder, item['name']))
        item['fingerprint'] = fingerprint
        item['already_sent'] = bool(fingerprint and fingerprint in sent_map)
        item['sent_id'] = sent_map.get(fingerprint, '')
    factories = [{'id': item.get('id'), 'name': item.get('name')}
                 for item in contacts_store.list_factories()]
    return jsonify({'success': True, 'files': files,
                    'factories': factories,
                    'semi_folder': semi_folder})


@app.route('/api/files/organize', methods=['POST'])
def api_files_organize():
    """把半成品文件夹中的文件按本地日期归档，旧日期文件夹迁入月份文件夹。"""
    folder = str(CONFIG.get('semi_folder') or '').strip()
    result = file_organizer.organize(folder)
    audit_log('files_organize', 'success' if result.get('success') else 'fail',
              folder=folder, moved=result.get('moved', 0),
              archived=result.get('archived') or [], message=result.get('message', ''))
    status = 200 if result.get('success') else 400
    return jsonify(result), status


@app.route('/api/sent/files', methods=['GET'])
def api_sent_files():
    try:
        limit = int(request.args.get('limit') or 200)
    except Exception:
        limit = 200
    limit = max(1, min(limit, 5000))
    return jsonify({'success': True, 'records': sent_store.list_records(limit)})


@app.route('/api/sent/status', methods=['GET'])
def api_sent_status():
    """供前端轮询异步退信结果；只返回状态与退信原因，不含任何凭据。"""
    sent_id = str(request.args.get('sent_id') or '').strip()
    record = sent_store.find(sent_id)
    if not record:
        return jsonify({'success': False, 'message': '发送记录不存在'}), 404
    failures = []
    for item in record.get('failures') or []:
        failures.append({
            'email': item.get('email') or '',
            'category': item.get('category') or 'unknown',
            'message_cn': item.get('message_cn') or '邮件被收件服务器退回',
            'code': item.get('code') or 0,
            'reason': item.get('reason') or '',
        })
    recipients = list(record.get('to') or []) + list(record.get('cc') or [])
    with _MONITOR_LOCK:
        monitoring = sent_id in _MONITOR_ACTIVE
    return jsonify({
        'success': True,
        'sent_id': sent_id,
        'status': record.get('status') or 'success',
        'message': record.get('message') or '',
        'failures': failures,
        'recipients': recipients,
        'delivered_count': max(0, len(recipients) - len({
            str(item.get('email') or '').lower() for item in failures})),
        'monitoring': monitoring,
    })


@app.route('/api/sent/resend', methods=['POST'])
def api_sent_resend():
    data = request.get_json(silent=True) or {}
    sent_id = str(data.get('sent_id') or '').strip()
    record = sent_store.find(sent_id)
    if not record:
        return jsonify({'success': False, 'message': '发送记录不存在'}), 404
    file_name = str(record.get('file_name') or '').strip()
    path = safe_attachment_path(CONFIG.get('semi_folder', ''), file_name)
    if not path:
        return jsonify({'success': False,
                        'message': '原附件不存在或已移出半成品文件夹，无法重发'}), 404
    current_fingerprint = sent_store.fingerprint_file(path)
    old_fingerprint = record.get('fingerprint') or ''
    if (old_fingerprint and current_fingerprint
            and old_fingerprint != current_fingerprint
            and not bool(data.get('allow_changed'))):
        return jsonify({'success': False, 'requires_confirmation': True,
                        'message': '文件内容已变化，请确认后重新发送',
                        'old_fingerprint': old_fingerprint,
                        'new_fingerprint': current_fingerprint}), 409
    target = str(data.get('resend_target') or '').strip().lower()
    if target not in ('failed', 'all'):
        target = 'failed' if record.get('status') == 'partial' else 'all'
    to_addrs = [str(item).strip() for item in (record.get('to') or []) if str(item).strip()]
    cc_addrs = [str(item).strip() for item in (record.get('cc') or []) if str(item).strip()]
    if target == 'failed':
        failed = []
        seen = set()
        for item in record.get('failed_recipients') or []:
            email = str(item.get('email') or '').strip()
            if email and email.lower() not in seen:
                seen.add(email.lower())
                failed.append(email)
        if not failed:
            return jsonify({'success': False, 'message': '该记录没有失败收件人可重发'}), 400
        to_addrs = failed
        cc_addrs = []
    draft = {
        'factory': record.get('factory') or '',
        'to_addrs': to_addrs, 'cc_addrs': cc_addrs,
        'subject': record.get('subject') or '',
        'body': record.get('body') or '',
        'body_html': record.get('body_html') or '',
        'attachment': file_name, 'attachments': [path],
    }
    result = send_with_fallback(draft, allow_fallback=True, record=True)
    result['factory'] = draft['factory']
    result['to_addrs'] = to_addrs
    result['cc_addrs'] = cc_addrs
    result['resend_of'] = sent_id
    audit.record_sent(
        'smtp_resend', draft['factory'], to_addrs, cc_addrs,
        draft['subject'], file_name, result.get('success', False),
        result.get('message', ''), request_id=getattr(g, 'request_id', None),
        ip=request.remote_addr, status=result.get('status'),
        sent_id=result.get('sent_id'),
        file_fingerprint=result.get('file_fingerprint'),
        failed_recipients=result.get('failed_recipients') or [],
        resend_of=sent_id,
    )
    return jsonify(result)


@app.route('/api/send', methods=['POST'])
def api_send():
    """发送邮件：按厂区解析收件人/抄送，附件为半成品文件夹内的 excel 文件。"""
    data = request.get_json(silent=True) or {}
    draft, error = resolve_draft(data)
    if error:
        audit_log('smtp_send', 'fail', message=error)
        return jsonify({'success': False, 'message': error}), 400
    lists = apply_recipients(draft, data)
    if not draft['to_addrs'] and not draft['cc_addrs']:
        message = '当前厂区/全局收件人均为空，请先在锚点管理页配置名单'
        audit_log('smtp_send', 'fail', message=message, factory=draft.get('factory'))
        return jsonify({'success': False, 'message': message}), 400
    result = send_with_fallback(draft, allow_fallback=True, record=True)
    audit.record_sent(
        result.get('mode') or 'smtp', draft.get('factory'),
        draft['to_addrs'], draft['cc_addrs'],
        draft['subject'], draft['attachment'], result.get('success', False),
        result.get('message', ''), request_id=getattr(g, 'request_id', None),
        ip=request.remote_addr, source=lists.get('source'),
        status=result.get('status'),
        sent_id=result.get('sent_id'),
        file_fingerprint=result.get('file_fingerprint'),
        failed_recipients=result.get('failed_recipients') or [],
    )
    result.update({
        'recipients': result.get('recipients', []),
        'to_addrs': draft['to_addrs'], 'cc_addrs': draft['cc_addrs'],
        'factory': draft.get('factory', ''), 'source': lists.get('source'),
    })
    return jsonify(result)


@app.route('/api/smtp/test_login', methods=['POST'])
def api_smtp_test_login():
    """只测试 SMTP 连接与登录（不发送邮件）；页面占位符 ****** 表示沿用已保存密码。"""
    data = request.get_json(silent=True) or {}
    merged = copy.deepcopy(CONFIG)
    for key in ('smtp_server', 'smtp_port', 'smtp_ssl', 'smtp_starttls',
                'smtp_user', 'smtp_password', 'from_addr', 'smtp_timeout'):
        if key in data:
            value = data[key]
            if key == 'smtp_password' and value in ('', '******'):
                continue  # 空值或脱敏占位符：沿用内存中的已保存密码
            merged[key] = value
    normalize_smtp(merged)
    result = mailer.test_login(mailer.smtp_config(merged))
    audit_log('smtp_test_login', 'success' if result.get('success') else 'fail',
              server=merged.get('smtp_server'), port=merged.get('smtp_port'),
              ssl=merged.get('smtp_ssl'), starttls=merged.get('smtp_starttls'),
              user=merged.get('smtp_user'),
              password_present=bool(merged.get('smtp_password')),
              authenticated=result.get('authenticated'),
              message=result.get('message'))
    return jsonify(result)


# ---------------------------------------------------------------------------
# 三条离线路径：状态 / 预检 / 操作
# ---------------------------------------------------------------------------
def _pywinauto_available():
    try:
        import importlib.util
        return importlib.util.find_spec('pywinauto') is not None
    except Exception:
        return False


@app.route('/api/paths/status', methods=['GET'])
def api_paths_status():
    paths = CONFIG.get('paths') or {}
    path1 = paths.get('path1') or {}
    path2 = paths.get('path2') or {}
    eml_dir = path1.get('eml_dir') or ''
    contacts = contacts_store.load()
    return jsonify({
        'success': True,
        'version': VERSION,
        'config': paths,
        'fill_full_info': bool(CONFIG.get('fill_full_info', True)),
        'config_file': CONFIG_FILE,
        'config_error': CONFIG_LOAD_ERROR,
        'config_backup': CONFIG_BACKUP,
        'detected': {
            'foxmail_exe': win_utils.find_foxmail_exe(path1.get('foxmail_exe') or path2.get('foxmail_exe')),
            'foxmail_windows': win_utils.list_foxmail_windows('foxmail'),
            'idle_seconds': round(win_utils.get_idle_seconds(), 1),
            'pywinauto': _pywinauto_available(),
            'eml_dir': eml_dir,
            'eml_files': path1_eml.list_emls(eml_dir, limit=8) if eml_dir else [],
            'gate': path2_gui.evaluate_gate(CONFIG),
            'smtp': smtp_summary(),
            'factories': [{'id': item.get('id'), 'name': item.get('name'),
                           'to_count': len(item.get('recipients') or []),
                           'cc_count': len(item.get('cc') or [])}
                          for item in contacts.get('factories', [])],
            'contacts': {
                'factory_count': len(contacts.get('factories', [])),
                'people_count': len(contacts.get('address_book', [])),
                'updated_at': contacts.get('updated_at', ''),
                'file': contacts_store.CONTACTS_FILE,
            },
            'logs': audit.stats(),
        },
    })


@app.route('/api/paths/preflight', methods=['POST'])
def api_paths_preflight():
    data = request.get_json(silent=True) or {}
    lists = resolve_recipients(data)
    effective = copy.deepcopy(CONFIG)
    # 允许对页面尚未保存的 SMTP/路径参数直接预检
    smtp_override = data.get('smtp')
    if isinstance(smtp_override, dict):
        for key in ('smtp_server', 'smtp_port', 'smtp_ssl', 'smtp_starttls',
                    'smtp_timeout', 'smtp_user', 'smtp_password', 'from_addr',
                    'to_addrs', 'semi_folder'):
            if key not in smtp_override:
                continue
            if key == 'smtp_password' and smtp_override[key] == '******':
                continue
            effective[key] = smtp_override[key]
        normalize_smtp(effective)
    paths_override = data.get('paths')
    if isinstance(paths_override, dict):
        effective['paths'] = deep_merge(effective.get('paths') or {}, paths_override)
        normalize_paths(effective)
    effective['to_addrs'] = (lists.get('to') or []) + (lists.get('cc') or [])
    result = preflight.run(
        effective,
        target=str(data.get('path') or 'all'),
        deep=bool(data.get('deep')),
        force=bool(data.get('force')),
        connect=bool(data.get('connect', True)),
    )
    result['factory'] = lists.get('factory', '')
    result['resolved'] = {'to': lists.get('to') or [], 'cc': lists.get('cc') or [],
                          'source': lists.get('source')}
    audit_log('preflight', 'success' if result.get('summary', {}).get('fail', 1) == 0 else 'fail',
              target=result.get('target'), factory=result['factory'],
              summary=result.get('summary'))
    return jsonify(result)


@app.route('/api/path1/list', methods=['GET'])
def api_path1_list():
    eml_dir = (CONFIG.get('paths', {}).get('path1') or {}).get('eml_dir', '')
    return jsonify({'success': True, 'eml_dir': eml_dir,
                    'files': path1_eml.list_emls(eml_dir)})


@app.route('/api/path1/prepare', methods=['POST'])
def api_path1_prepare():
    data = request.get_json(silent=True) or {}
    draft, error = resolve_draft(data)
    if error:
        audit_log('path1_prepare', 'fail', message=error)
        return jsonify({'success': False, 'message': error}), 400
    lists = apply_recipients(draft, data)
    if not draft['to_addrs'] and not draft['cc_addrs']:
        message = '当前厂区/全局收件人均为空，请先在锚点管理页配置名单'
        audit_log('path1_prepare', 'fail', message=message, factory=draft.get('factory'))
        return jsonify({'success': False, 'message': message}), 400
    path1 = CONFIG.get('paths', {}).get('path1') or {}
    full_info = bool(CONFIG.get('fill_full_info', True))
    result = path1_eml.build_eml(
        draft['subject'], draft['body'], draft['attachments'],
        path1.get('eml_dir') or '',
        CONFIG.get('from_addr', ''), draft['to_addrs'], draft['cc_addrs'],
        body_html=draft.get('body_html') or None,
        to_entries=(draft.get('to_entries') or None) if full_info else None,
        cc_entries=(draft.get('cc_entries') or None) if full_info else None,
    )
    result['factory'] = draft.get('factory', '')
    result['to_addrs'] = draft['to_addrs']
    result['cc_addrs'] = draft['cc_addrs']
    audit_log('path1_prepare', 'success' if result.get('success') else 'fail',
              factory=draft.get('factory'), source=lists.get('source'),
              eml=result.get('filename'), message=result.get('message'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/path1/verify', methods=['POST'])
def api_path1_verify():
    data = request.get_json(silent=True) or {}
    fp = resolve_eml(data.get('eml') or data.get('name'))
    if not fp:
        return jsonify({'success': False, 'message': 'EML 文件不存在或不在输出目录内'}), 400
    return jsonify({'success': True, 'path': fp, 'verify': path1_eml.verify_eml(fp)})


@app.route('/api/path1/deliver', methods=['POST'])
def api_path1_deliver():
    data = request.get_json(silent=True) or {}
    fp = resolve_eml(data.get('eml') or data.get('name'))
    if not fp:
        return jsonify({'success': False, 'message': 'EML 文件不存在或不在输出目录内'}), 400
    result = path1_eml.deliver(fp, CONFIG, mode=data.get('mode'),
                               force=bool(data.get('force')))
    audit_log('path1_deliver', 'success' if result.get('success') else 'fail',
              eml=os.path.basename(fp), mode=result.get('mode'), message=result.get('message'))
    return jsonify(result)


@app.route('/api/path1/trigger', methods=['POST'])
def api_path1_trigger():
    data = request.get_json(silent=True) or {}
    result = path1_eml.trigger_send(CONFIG, keys=data.get('keys'))
    audit_log('path1_trigger', 'success' if result.get('success') else 'fail',
              keys=data.get('keys') or CONFIG['paths']['path1'].get('trigger_key'),
              window=(result.get('window') or {}).get('title'),
              foreground=result.get('foreground'),
              message=result.get('message'))
    return jsonify(result)


@app.route('/api/path1/open', methods=['POST'])
def api_path1_open():
    data = request.get_json(silent=True) or {}
    fp = resolve_eml(data.get('eml') or data.get('name'))
    if not fp:
        return jsonify({'success': False, 'message': 'EML 文件不存在或不在输出目录内'}), 400
    if sys.platform != 'win32':
        return jsonify({'success': False, 'message': '仅 Windows 支持默认程序打开'}), 400
    try:
        os.startfile(fp)  # noqa: S606 - 本机桌面工具
        audit_log('path1_open', 'success', eml=os.path.basename(fp))
        return jsonify({'success': True, 'message': '已用默认程序打开 EML（通常为只读预览）',
                        'path': fp})
    except Exception as exc:
        audit_log('path1_open', 'fail', eml=os.path.basename(fp), message=str(exc))
        return jsonify({'success': False, 'message': f'打开失败：{exc}'}), 500


@app.route('/api/path2/windows', methods=['GET'])
def api_path2_windows():
    keyword = request.args.get('keyword') or 'Foxmail'
    return jsonify(path2_gui.dump_windows(keyword))


@app.route('/api/path2/controls', methods=['POST', 'GET'])
def api_path2_controls():
    data = request.get_json(silent=True) or {}
    keyword = data.get('keyword') or request.args.get('keyword') or 'Foxmail'
    target = data.get('target') or request.args.get('target')
    hwnd = data.get('hwnd') or request.args.get('hwnd')
    return jsonify(path2_gui.dump_controls(keyword, target=target, hwnd=hwnd))


@app.route('/api/path2/run', methods=['POST'])
def api_path2_run():
    data = request.get_json(silent=True) or {}
    draft, error = resolve_draft(data)
    if error:
        audit_log('path2_run', 'fail', message=error)
        return jsonify({'success': False, 'message': error}), 400
    lists = apply_recipients(draft, data)
    if not draft['to_addrs'] and not draft['cc_addrs']:
        message = '当前厂区/全局收件人均为空，请先在锚点管理页配置名单'
        audit_log('path2_run', 'fail', message=message, factory=draft.get('factory'))
        return jsonify({'success': False, 'message': message}), 400
    gui_draft = dict(draft)
    # GUI 路径只操作一个收件人输入框，将抄送合并进收件人并在日志中保留原始分组
    gui_draft['to_addrs'] = draft['to_addrs'] + draft['cc_addrs']
    gui_draft['to_entries'] = list(draft.get('to_entries') or []) + \
        list(draft.get('cc_entries') or [])
    dry_run = data.get('dry_run')
    if dry_run is None:
        dry_run = bool(CONFIG['paths']['path2'].get('dry_run', True))
    effective = CONFIG
    if 'fill_full_info' in data:
        effective = copy.deepcopy(CONFIG)
        effective['fill_full_info'] = bool(data.get('fill_full_info'))
    result = path2_gui.run(gui_draft, effective, force=bool(data.get('force')),
                           dry_run=bool(dry_run))
    result['factory'] = draft.get('factory', '')
    result['to_addrs'] = draft['to_addrs']
    result['cc_addrs'] = draft['cc_addrs']
    result['source'] = lists.get('source')
    if result.get('success') and not dry_run:
        _record_send_store(draft, result, 'path2_gui')
        audit.record_sent(
            'path2_gui', draft.get('factory'), draft['to_addrs'], draft['cc_addrs'],
            draft['subject'], draft['attachment'], True, result.get('message', ''),
            request_id=getattr(g, 'request_id', None), ip=request.remote_addr,
            status=result.get('status'), sent_id=result.get('sent_id'),
            file_fingerprint=result.get('file_fingerprint'),
        )
    log_lines = [str(line) for line in (result.get('log') or []) if str(line).strip()]
    audit_log('path2_run', 'success' if result.get('success') else 'fail',
              dry_run=bool(dry_run), factory=draft.get('factory'),
              message=result.get('message'),
              steps=len(log_lines),
              log_tail=' | '.join(log_lines[-8:])[:1200])
    return jsonify(result)


# ---------------------------------------------------------------------------
# 锚点管理：厂区名单 / 通讯录 / 日志
# ---------------------------------------------------------------------------
@app.route('/api/contacts', methods=['GET'])
def api_contacts_get():
    data = contacts_store.load()
    hint = ''
    if any(key in CONFIG for key in ('factories', 'address_book')):
        hint = ('检测到 config.json 中存在 factories/address_book 字段，但厂区与通讯录'
                '不会从 config.json 读取；实际数据文件为：%s。请在锚点管理页新建/编辑，'
                '或直接修改该 contacts.json 后点击“重新加载”。'
                % contacts_store.CONTACTS_FILE)
    return jsonify({'success': True, 'data': data,
                    'factories': data.get('factories', []),
                    'address_book': data.get('address_book', []),
                    'file': contacts_store.CONTACTS_FILE,
                    'hint': hint,
                    'updated_at': data.get('updated_at', '')})


@app.route('/api/contacts/factory', methods=['POST'])
def api_contacts_factory_save():
    data = request.get_json(silent=True) or {}
    result = contacts_store.upsert_factory(data)
    audit_log('contacts_factory_save', 'success' if result.get('success') else 'fail',
              factory=data.get('name'), factory_id=data.get('id'),
              recipients=data.get('recipients'), cc=data.get('cc'),
              message=result.get('message'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/contacts/factory/<factory_id>', methods=['DELETE'])
def api_contacts_factory_delete(factory_id):
    result = contacts_store.delete_factory(factory_id)
    audit_log('contacts_factory_delete', 'success' if result.get('success') else 'fail',
              factory_id=factory_id, message=result.get('message'))
    return jsonify(result), (200 if result.get('success') else 404)


@app.route('/api/contacts/factories/reorder', methods=['POST'])
def api_contacts_factories_reorder():
    """保存厂区卡片拖拽排序；ids 为按显示顺序排列的厂区 id。"""
    data = request.get_json(silent=True) or {}
    ids = data.get('ids')
    if ids is None:
        ids = data.get('factory_ids')
    if not isinstance(ids, list):
        return jsonify({'success': False, 'message': 'ids 必须是厂区 id 数组'}), 400
    result = contacts_store.reorder_factories(ids)
    audit_log('contacts_factory_reorder',
              'success' if result.get('success') else 'fail',
              ids=ids, count=len(ids), message=result.get('message'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/contacts/person', methods=['POST'])
def api_contacts_person_save():
    data = request.get_json(silent=True) or {}
    result = contacts_store.upsert_person(data)
    audit_log('contacts_person_save', 'success' if result.get('success') else 'fail',
              person_id=data.get('id'), email=data.get('email'),
              message=result.get('message'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/contacts/person/<person_id>', methods=['DELETE'])
def api_contacts_person_delete(person_id):
    result = contacts_store.delete_person(person_id)
    audit_log('contacts_person_delete', 'success' if result.get('success') else 'fail',
              person_id=person_id, message=result.get('message'))
    return jsonify(result), (200 if result.get('success') else 404)


@app.route('/api/contacts/resolve', methods=['GET'])
def api_contacts_resolve():
    factory = request.args.get('factory', '')
    file_name = (request.args.get('file') or request.args.get('attachment')
                 or request.args.get('file_name') or '')
    file_type = file_types.detect_file_type(file_name) if file_name else ''
    if not file_type:
        file_type = request.args.get('file_type', '')
    lists = contacts_store.resolve_lists(
        factory, CONFIG.get('to_addrs'), file_type=file_type)
    return jsonify(lists)


@app.route('/api/contacts/import_global', methods=['POST'])
def api_contacts_import_global():
    result = contacts_store.import_global(CONFIG.get('to_addrs'))
    audit_log('contacts_import_global', 'success' if result.get('success') else 'fail',
              added=result.get('added'), message=result.get('message'))
    return jsonify(result)


@app.route('/api/contacts/import_contacts', methods=['POST'])
def api_contacts_import_contacts():
    data = request.get_json(silent=True) or {}
    result = contacts_store.import_contacts(
        data.get('text') or '', str(data.get('default_factory') or '').strip())
    audit_log('contacts_import_contacts', 'success' if result.get('success') else 'fail',
              added=result.get('added'), updated=result.get('updated'),
              skipped=result.get('skipped'), invalid=len(result.get('invalid') or []),
              message=result.get('message'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/contacts/import_factory', methods=['POST'])
def api_contacts_import_factory():
    data = request.get_json(silent=True) or {}
    result = contacts_store.import_factory_contacts(str(data.get('factory') or '').strip())
    audit_log('contacts_import_factory', 'success' if result.get('success') else 'fail',
              factory=data.get('factory'), added=result.get('added'),
              updated=result.get('updated'), skipped=result.get('skipped'),
              message=result.get('message'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/contacts/export', methods=['GET'])
def api_contacts_export():
    text = contacts_store.export_address_lines()
    return app.response_class(
        text, mimetype='text/plain; charset=utf-8',
        headers={'Content-Disposition': 'attachment; filename=address_book.txt'},
    )


@app.route('/api/logs', methods=['GET'])
def api_logs():
    kind = request.args.get('kind', 'operation')
    try:
        limit = int(request.args.get('limit', 200))
    except Exception:
        limit = 200
    limit = max(1, min(1000, limit))
    return jsonify({'success': True, 'kind': kind,
                    'events': audit.read_events(kind, limit),
                    'stats': audit.stats(), 'log_dir': audit.LOG_DIR})


@app.route('/api/logs/download', methods=['GET'])
def api_logs_download():
    kind = request.args.get('kind', 'operation')
    path = audit.SENT_LOG if str(kind).lower() == 'sent' else audit.OP_LOG
    if not os.path.isfile(path):
        return jsonify({'success': False, 'message': '日志文件尚未生成'}), 404
    return send_file(path, as_attachment=True, download_name=os.path.basename(path))


DESKTOP_COMMAND = None
# 退出信号：无论托盘是否存活、当前是桌面还是 Web 模式，页面/托盘都能让主循环退出。
EXIT_EVENT = threading.Event()


def set_desktop_command(handler):
    """由 desktop 模块注册托盘命令入口（仅本机可用）。"""
    global DESKTOP_COMMAND
    DESKTOP_COMMAND = handler


def request_exit():
    """设置进程级退出信号；幂等。"""
    EXIT_EVENT.set()


@app.route('/api/desktop/control', methods=['POST'])
def api_desktop_control():
    """本机控制主窗口：show/hide/toggle/manage/exit（供测试与页面集成）。"""
    if request.remote_addr not in ('127.0.0.1', '::1'):
        return jsonify({'success': False, 'message': '仅允许本机调用'}), 403
    data = request.get_json(silent=True) or {}
    action = str(data.get('action') or '').strip().lower()
    if action not in ('show', 'hide', 'toggle', 'manage', 'exit'):
        return jsonify({'success': False, 'message': '不支持的操作：%s' % action}), 400
    handler = DESKTOP_COMMAND
    if action == 'exit':
        # 退出不依赖托盘命令通道：托盘丢失或 Web 模式时同样有效。
        request_exit()
        if callable(handler):
            try:
                handler(action)
            except Exception as exc:
                audit_log('desktop_control', 'warn', command=action,
                          message='托盘命令发送失败，已使用退出信号：%s' % exc)
        audit_log('desktop_control', 'success', command=action)
        return jsonify({'success': True, 'action': action})
    if not callable(handler):
        return jsonify({'success': False, 'message': '当前为 Web 模式，未启用桌面托盘'}), 503
    try:
        handler(action)
        audit_log('desktop_control', 'success', command=action)
    except Exception as exc:
        audit_log('desktop_control', 'fail', command=action, message=str(exc))
        return jsonify({'success': False, 'message': str(exc)}), 500
    return jsonify({'success': True, 'action': action})


def _message_box(text, error=True):
    """启动失败时给出可见提示（Windows 弹窗，其他平台打印）。"""
    try:
        if sys.platform == 'win32':
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, str(text), '邮件发送工具', 0x10 if error else 0x40)
            return
    except Exception:
        pass
    print(text)


def _http_json(url, method='GET', payload=None, timeout=1.5):
    """本地 API 调用（不依赖 requests）。"""
    import urllib.request
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    request_obj = urllib.request.Request(
        url, data=data, method=method,
        headers={'Content-Type': 'application/json; charset=utf-8'})
    with urllib.request.urlopen(request_obj, timeout=timeout) as response:
        raw = response.read().decode('utf-8', 'replace')
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {}
        return response.status, parsed


def _activate_existing(port):
    """已有实例在运行时：显示其主窗口（托盘模式）或打开浏览器（Web 模式）。"""
    base = 'http://127.0.0.1:%d' % port
    for _ in range(6):
        try:
            status, data = _http_json(base + '/api/paths/status', timeout=1.0)
            if data.get('success'):
                try:
                    code, _ = _http_json(base + '/api/desktop/control', 'POST',
                                         {'action': 'show'}, timeout=1.5)
                    if code == 200:
                        print('已检测到运行中的实例，已显示其主窗口。')
                        return True
                except Exception:
                    pass
                try:
                    webbrowser.open(base + '/')
                except Exception:
                    pass
                print('已检测到运行中的实例，请在浏览器或系统托盘中打开。')
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _wait_until_exit(serving_thread, poll_seconds=0.5):
    """阻塞主线程，直到收到退出信号、服务线程结束或 Ctrl+C。"""
    try:
        while serving_thread.is_alive() and not EXIT_EVENT.is_set():
            EXIT_EVENT.wait(poll_seconds)
    except KeyboardInterrupt:
        EXIT_EVENT.set()


if __name__ == '__main__':
    import argparse
    import multiprocessing
    import threading
    import webbrowser

    from werkzeug.serving import make_server

    multiprocessing.freeze_support()

    parser = argparse.ArgumentParser(description='邮件发送工具')
    parser.add_argument('--web', '--no-tray', dest='web', action='store_true',
                        help='仅运行 Web 服务，不启用系统托盘/主窗口')
    parser.add_argument('--browser', action='store_true',
                        help='Web 模式下自动打开默认浏览器')
    parser.add_argument('--port', type=int, default=None, help='覆盖监听端口')
    args = parser.parse_args()

    port = args.port or CONFIG.get('server_port', 5100)
    base_url = 'http://127.0.0.1:%d/' % port
    print('📧 邮件发送工具 v%s' % VERSION)
    print('🌐 服务地址：%s' % base_url)
    print('📁 半成品文件夹：%s' % (CONFIG.get('semi_folder') or '未配置（请在页面配置）'))
    print('🛤️  路径一 EML 目录：%s' % CONFIG['paths']['path1']['eml_dir'])
    print('📒 锚点管理页：%smanage' % base_url)
    print('🗂️  操作日志：%s' % audit.OP_LOG)

    instance_guard = None
    try:
        import instance_guard
        if not instance_guard.acquire(port):
            print('⚠️ 检测到同一端口已有实例运行，正在尝试激活已有窗口...')
            audit.log_event('app_start', 'success', mode='duplicate',
                            version=VERSION, port=port)
            if not _activate_existing(port):
                _message_box('程序已在运行，但主窗口暂时无法激活。\n'
                             '请查看系统托盘，或结束残留的“邮件发送工具.exe”后重试。')
            sys.exit(0)
    except SystemExit:
        raise
    except Exception as exc:
        print('⚠️ 单实例检查失败（继续启动）：%s' % exc)

    # 兼容旧版本/无互斥量的残留实例：端口已有本程序响应时不再重复启动
    try:
        _code, _data = _http_json(base_url + 'api/paths/status', timeout=0.8)
        if _data.get('success'):
            print('⚠️ 检测到端口 %d 已有本程序实例，正在激活...' % port)
            audit.log_event('app_start', 'success', mode='duplicate',
                            version=VERSION, port=port, source='port_probe')
            if not _activate_existing(port):
                _message_box('端口 %d 已被本程序占用，但主窗口无法激活。\n'
                             '请查看系统托盘或结束残留进程后重试。' % port)
            if instance_guard:
                instance_guard.release()
            sys.exit(0)
    except Exception:
        pass

    audit.log_event('app_start', 'success',
                    mode='web' if args.web else 'desktop',
                    version=VERSION, port=port,
                    frozen=bool(getattr(sys, 'frozen', False)),
                    executable=sys.executable)

    try:
        server = make_server('0.0.0.0', port, app, threaded=True)
    except OSError as exc:
        audit.log_event('app_start', 'fail', message='端口绑定失败：%s' % exc, port=port)
        _message_box('端口 %d 被占用：%s\n\n请关闭占用程序后重试。' % (port, exc))
        if instance_guard:
            instance_guard.release()
        sys.exit(1)

    serving_thread = threading.Thread(target=server.serve_forever, daemon=True)
    serving_thread.start()

    try:
        if args.web:
            print('🖥️  运行模式：Web 服务（无托盘）')
            if args.browser:
                threading.Timer(1.0, lambda: webbrowser.open(base_url)).start()
            _wait_until_exit(serving_thread)
            server.shutdown()
        else:
            desktop_started = False
            try:
                import desktop
                print('🖥️  运行模式：系统托盘常驻（页面在默认浏览器中打开）')
                desktop_started = desktop.run(base_url, VERSION, command_hook=set_desktop_command)
            except Exception as exc:
                print('⚠️ 托盘模式启动失败：%s' % exc)
                audit.log_event('desktop_tray', 'fail', event='startup_exception', message=str(exc))
            if desktop_started:
                server.shutdown()
            else:
                print('⚠️ 桌面主窗口不可用，已回退为浏览器模式（后台服务继续运行）')
                audit.log_event('desktop_tray', 'fail', event='fallback_browser',
                                message='桌面主窗口未正常保持，回退浏览器模式')
                threading.Timer(1.0, lambda: webbrowser.open(base_url)).start()
                _wait_until_exit(serving_thread)
                server.shutdown()
    finally:
        if instance_guard:
            instance_guard.release()
