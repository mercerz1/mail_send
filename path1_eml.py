# -*- coding: utf-8 -*-
"""路径一：生成标准 .eml 文件，并做最小化投递/触发。

设计原则：
- 邮件构造完全使用 Python 标准库 email（RFC 5322/2047/2231），不发网络请求；
- 投递方式可配置（发件箱目录 / Foxmail 命令行 / 系统默认程序 / 仅生成）；
- 触发发送只做“最小动作”（默认 F4 收发），不接管界面；
- 所有函数返回结构化结果，不向调用方抛出异常。
"""
import mimetypes
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime, make_msgid

import mailer
import win_utils

EXCEL_MIME = {
    '.xlsx': ('application', 'vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
    '.xls': ('application', 'vnd.ms-excel'),
}


def _path1_config(config):
    return ((config or {}).get('paths') or {}).get('path1') or {}


def _check(name, status, detail, hint=''):
    return {'name': name, 'status': status, 'detail': detail, 'hint': hint}


def _safe_stem(text, fallback='mail', limit=80):
    text = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', str(text or '')).strip(' ._')
    text = re.sub(r'\s+', ' ', text)
    if not text:
        text = fallback
    return text[:limit]


def _unique_path(folder, stem, suffix='.eml'):
    candidate = os.path.join(folder, stem + suffix)
    index = 1
    while os.path.exists(candidate):
        candidate = os.path.join(folder, '%s_%d%s' % (stem, index, suffix))
        index += 1
    return candidate


def build_eml(subject, body, attachment_paths, eml_dir, from_addr, to_addrs,
              cc_addrs=None, body_html=None, to_entries=None, cc_entries=None):
    """构造标准 .eml 文件并回读校验。

    返回 {success, path, filename, size, verify, message}
    """
    try:
        to_addrs = [str(a).strip() for a in (to_addrs or []) if str(a).strip()]
        cc_addrs = [str(a).strip() for a in (cc_addrs or []) if str(a).strip()]
        if not from_addr:
            return {'success': False, 'message': '发件人地址未配置，无法生成 EML'}
        if not to_addrs and not cc_addrs:
            return {'success': False, 'message': '收件人/抄送列表为空，无法生成 EML'}
        seen = {item.lower() for item in to_addrs}
        cc_addrs = [item for item in cc_addrs if item.lower() not in seen]
        eml_dir = os.path.abspath(eml_dir)
        os.makedirs(eml_dir, exist_ok=True)

        msg = EmailMessage()
        msg['From'] = from_addr
        if to_addrs:
            msg['To'] = mailer.address_header(to_addrs, to_entries)
        if cc_addrs:
            msg['Cc'] = mailer.address_header(cc_addrs, cc_entries)
        msg['Subject'] = subject or '(无主题)'
        msg['Date'] = format_datetime(datetime.now().astimezone())
        domain = from_addr.split('@')[-1] if '@' in from_addr else None
        msg['Message-ID'] = make_msgid(domain=domain)
        msg.set_content(body or '', subtype='plain', charset='utf-8')
        if body_html:
            msg.add_alternative(body_html, subtype='html', charset='utf-8')

        for path in attachment_paths or []:
            path = os.path.abspath(path)
            if not os.path.isfile(path):
                return {'success': False, 'message': '附件不存在：%s' % path}
            with open(path, 'rb') as handle:
                content = handle.read()
            ext = os.path.splitext(path)[1].lower()
            maintype, subtype = EXCEL_MIME.get(ext, ('', ''))
            if not maintype:
                guessed = mimetypes.guess_type(path)[0] or 'application/octet-stream'
                maintype, _, subtype = guessed.partition('/')
                subtype = subtype or 'octet-stream'
            msg.add_attachment(content, maintype=maintype or 'application',
                               subtype=subtype or 'octet-stream',
                               filename=os.path.basename(path))

        stem = '%s_%s' % (datetime.now().strftime('%Y%m%d_%H%M%S'), _safe_stem(subject))
        target = _unique_path(eml_dir, stem)
        payload = msg.as_bytes(policy=policy.SMTP)
        with open(target, 'wb') as handle:
            handle.write(payload)

        verify = verify_eml(target)
        return {
            'success': True,
            'path': target,
            'filename': os.path.basename(target),
            'size': len(payload),
            'verify': verify,
            'message': 'EML 已生成：%s' % os.path.basename(target),
        }
    except Exception as exc:
        return {'success': False, 'message': '生成 EML 失败：%s' % exc}


def verify_eml(path):
    """回读 .eml，校验关键头与附件，返回结构化信息。"""
    try:
        with open(path, 'rb') as handle:
            msg = BytesParser(policy=policy.default).parse(handle)
        issues = []
        if not msg.get('From'):
            issues.append('缺少 From 头')
        if not msg.get('To') and not msg.get('Cc'):
            issues.append('缺少 To/Cc 头')
        if not msg.get('Subject'):
            issues.append('缺少 Subject 头')
        attachments = []
        for part in msg.iter_attachments():
            attachments.append({
                'filename': part.get_filename() or '',
                'size': len(part.get_payload(decode=True) or b''),
                'content_type': part.get_content_type(),
            })
        return {
            'valid': not issues,
            'issues': issues,
            'subject': str(msg.get('Subject') or ''),
            'from': str(msg.get('From') or ''),
            'to': str(msg.get('To') or ''),
            'cc': str(msg.get('Cc') or ''),
            'date': str(msg.get('Date') or ''),
            'attachments': attachments,
        }
    except Exception as exc:
        return {'valid': False, 'issues': ['解析失败：%s' % exc],
                'subject': '', 'from': '', 'to': '', 'cc': '', 'date': '', 'attachments': []}


def list_emls(eml_dir, limit=100):
    """列出 EML 输出目录下的 .eml（新→旧）。"""
    eml_dir = os.path.abspath(eml_dir or '')
    if not eml_dir or not os.path.isdir(eml_dir):
        return []
    files = []
    try:
        for name in os.listdir(eml_dir):
            path = os.path.join(eml_dir, name)
            if not name.lower().endswith('.eml') or not os.path.isfile(path):
                continue
            stat = os.stat(path)
            files.append({
                'name': name,
                'path': path,
                'size': stat.st_size,
                'mtime': datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
                'mtime_ts': stat.st_mtime,
            })
    except Exception:
        return []
    files.sort(key=lambda item: item['mtime_ts'], reverse=True)
    for item in files:
        item.pop('mtime_ts', None)
    return files[:limit]


def _outbox_is_proprietary(outbox_dir):
    """判断目录是否为 Foxmail 私有发件箱（out.box/out.indx）。"""
    try:
        names = {name.lower() for name in os.listdir(outbox_dir)}
    except Exception:
        return False
    return 'out.box' in names or 'out.indx' in names


def _outbox_has_eml(outbox_dir):
    try:
        return any(name.lower().endswith('.eml') for name in os.listdir(outbox_dir))
    except Exception:
        return False


def _looks_like_account_root(folder):
    """识别 Foxmail 账号根目录（含 Accounts/Mails/Indexes 等）。

    用户曾把账号根目录误填为“发件箱目录”，复制进去的 .eml 不会进入发件箱，
    Foxmail 也不会发送。这里提前拦截，避免继续产生“已投递但没发出去”的假象。
    """
    try:
        names = {name.lower() for name in os.listdir(folder)}
    except Exception:
        return False
    return 'accounts' in names and bool(names & {'mails', 'indexes', 'boxes'})


def deliver(eml_path, config, mode=None, force=False):
    """把 .eml 投递到目标客户端/目录。

    mode: auto | outbox_drop | foxmail_cli | default_app | manual
    force=True 时允许在发件箱目录已存在同名文件的情况下继续投递（会生成 _1 副本）。
    """
    cfg = _path1_config(config)
    eml_path = os.path.abspath(eml_path or '')
    if not os.path.isfile(eml_path):
        return {'success': False, 'mode': '', 'message': 'EML 文件不存在：%s' % eml_path}
    if not eml_path.lower().endswith('.eml'):
        return {'success': False, 'mode': '', 'message': '仅支持投递 .eml 文件'}

    mode = str(mode or cfg.get('delivery') or 'auto').lower()
    outbox_dir = str(cfg.get('outbox_dir') or '').strip()
    if outbox_dir:
        outbox_dir = os.path.abspath(outbox_dir)

    if mode == 'auto':
        if (outbox_dir and os.path.isdir(outbox_dir)
                and not _outbox_is_proprietary(outbox_dir)
                and not _looks_like_account_root(outbox_dir)):
            mode = 'outbox_drop'
        elif win_utils.find_foxmail_exe(cfg.get('foxmail_exe')):
            mode = 'foxmail_cli'
        else:
            mode = 'default_app'

    if mode == 'outbox_drop':
        if not outbox_dir:
            return {'success': False, 'mode': mode, 'message': '未配置 Foxmail 发件箱目录'}
        if not os.path.isdir(outbox_dir):
            return {'success': False, 'mode': mode, 'message': '发件箱目录不存在：%s' % outbox_dir,
                    'hint': '请在 Foxmail 设置 → 高级 → 邮件存储位置 中确认目录后填写'}
        if _outbox_is_proprietary(outbox_dir):
            return {
                'success': False, 'mode': mode,
                'message': '该目录是 Foxmail 私有存储（out.box/out.indx），不能通过复制 .eml 直接进入发件箱',
                'hint': '请改用 foxmail_cli 投递，或使用路径二 GUI 自动化；详见帮助文档“路径一”说明',
            }
        if _looks_like_account_root(outbox_dir):
            return {
                'success': False, 'mode': mode,
                'message': '该目录是 Foxmail 账号根目录（含 Accounts/Mails/Indexes），不是发件箱',
                'hint': ('把 .eml 复制到账号根目录不会进入发件箱，Foxmail 也不会发送；'
                         '请改用“用 SMTP 直接发送”，或把投递方式改为“仅生成/命令行”后按提示操作'),
            }
        stem = os.path.splitext(os.path.basename(eml_path))[0]
        same_name = os.path.join(outbox_dir, stem + '.eml')
        if os.path.exists(same_name) and not force:
            return {
                'success': False, 'mode': mode, 'needs_confirm': True,
                'path': same_name,
                'message': '发件箱目录已存在同名文件：%s' % os.path.basename(same_name),
                'hint': '可能是重复投递。确认需要再投递一份请点击“仍然投递”，否则请先在 Foxmail 中处理原文件',
            }
        try:
            target = _unique_path(outbox_dir, stem)
            shutil.copy2(eml_path, target)
            return {
                'success': True, 'mode': mode, 'path': target,
                'verified': _outbox_has_eml(outbox_dir),
                'message': '已复制到发件箱目录：%s' % target,
                'hint': '若 Foxmail 不认该文件，请使用路径二或手动导入；客户端对 .eml 发件箱的支持需实机验证',
            }
        except Exception as exc:
            return {'success': False, 'mode': mode, 'message': '复制到发件箱失败：%s' % exc}

    if mode == 'foxmail_cli':
        exe = win_utils.find_foxmail_exe(cfg.get('foxmail_exe'))
        if not exe:
            return {'success': False, 'mode': mode,
                    'message': '未找到 Foxmail.exe，请在路径配置中填写完整路径',
                    'hint': '常见路径：C:\\Program Files\\Foxmail 7.2\\Foxmail.exe'}
        template = str(cfg.get('cli_args') or '').strip()
        try:
            if template:
                import shlex
                parts = shlex.split(template.format(exe=exe, eml=eml_path), posix=False)
                proc = subprocess.Popen(parts, cwd=os.path.dirname(exe))
            else:
                proc = subprocess.Popen([exe, eml_path], cwd=os.path.dirname(exe))
        except Exception:
            # 模板无法被解析时退回最稳妥的参数列表方式
            try:
                proc = subprocess.Popen([exe, eml_path], cwd=os.path.dirname(exe))
            except Exception as exc:
                return {'success': False, 'mode': mode, 'message': '启动 Foxmail 失败：%s' % exc}
        return {
            'success': True, 'mode': mode, 'pid': proc.pid, 'exe': exe,
            'message': '已调用 Foxmail 打开 EML（PID %s）' % proc.pid,
            'hint': 'Foxmail 可能以只读方式打开 EML；确认后可再用“触发收发”或改走路径二',
        }

    if mode == 'default_app':
        if sys.platform != 'win32':
            return {'success': False, 'mode': mode, 'message': '当前系统不支持默认程序打开'}
        try:
            os.startfile(eml_path)  # noqa: S606 - Windows 专用
            return {'success': True, 'mode': mode, 'path': eml_path,
                    'message': '已用系统默认程序打开 EML（通常为只读预览）',
                    'hint': '预览确认内容无误后，请使用 Foxmail 另存/转发或改用路径二发送'}
        except Exception as exc:
            return {'success': False, 'mode': mode, 'message': '打开 EML 失败：%s' % exc}

    if mode == 'manual':
        return {'success': True, 'mode': mode, 'path': eml_path,
                'message': '已生成 EML，可手动拖入 Foxmail 或双击预览',
                'hint': '这是无副作用的准备模式'}

    return {'success': False, 'mode': mode, 'message': '未知投递方式：%s' % mode}


def trigger_send(config, keys=None, title_keyword=None):
    """向 Foxmail 窗口发送最小按键（默认 F4 收取/发送）。

    只认 Foxmail.exe 进程的窗口；前台不是 Foxmail（例如企业微信）时
    一律取消发送，避免 F4 等按键触发第三方程序的全局快捷键。
    """
    cfg = _path1_config(config)
    keys = keys or cfg.get('trigger_key') or 'F4'
    title_keyword = title_keyword or cfg.get('window_title') or 'Foxmail'
    wait_seconds = float(cfg.get('trigger_wait_seconds') or 5)
    result = win_utils.send_hotkey_to_foxmail(keys, wait_seconds=wait_seconds,
                                              title_keyword=title_keyword)
    if result.get('success'):
        result['message'] = (
            '已向 Foxmail 发送 %s。该操作只会让 Foxmail 发送其发件箱/草稿箱中已有的邮件，'
            '不会把本工具生成的 EML 自动加入发件箱；若需本工具直接发信，请使用“用 SMTP 直接发送”' % keys)
    else:
        result.setdefault('hint', '若 Foxmail 以管理员身份运行，请同样以管理员身份运行本工具；或手动点击“收取/发送”')
    return result


def precheck(config, deep=False):
    """路径一前置校验：EML 生成与投递所需条件。"""
    cfg = _path1_config(config)
    checks = []
    checks.append(_check('运行平台', 'pass' if sys.platform == 'win32' else 'warn',
                         '当前系统：%s' % sys.platform,
                         '' if sys.platform == 'win32' else '路径一的客户端投递/触发依赖 Windows'))

    eml_dir = os.path.abspath(cfg.get('eml_dir') or '')
    if not eml_dir:
        checks.append(_check('EML 输出目录', 'fail', '未配置 EML 输出目录', '请填写目录后保存'))
    else:
        try:
            os.makedirs(eml_dir, exist_ok=True)
            probe = os.path.join(eml_dir, '.write_test')
            with open(probe, 'w', encoding='utf-8') as handle:
                handle.write('ok')
            os.remove(probe)
            checks.append(_check('EML 输出目录', 'pass', '可写：%s' % eml_dir))
        except Exception as exc:
            checks.append(_check('EML 输出目录', 'fail', '不可写：%s（%s）' % (eml_dir, exc),
                                 '请更换目录或检查权限'))

    from_addr = str(config.get('from_addr') or '').strip()
    checks.append(_check('发件人地址', 'pass' if from_addr else 'fail',
                         from_addr or '未配置',
                         '' if from_addr else '请在邮件配置中填写发件人地址（用于 EML From 头）'))

    to_addrs = [a for a in (config.get('to_addrs') or []) if str(a).strip()]
    checks.append(_check('收件人', 'pass' if to_addrs else 'fail',
                         '共 %d 个收件人' % len(to_addrs),
                         '' if to_addrs else '请在邮件配置中填写收件人'))

    exe = win_utils.find_foxmail_exe(cfg.get('foxmail_exe'))
    checks.append(_check('Foxmail 程序', 'pass' if exe else 'warn',
                         exe or '未探测到（仅生成 EML 不受影响）',
                         '' if exe else '如需命令行投递/触发，请填写 Foxmail.exe 完整路径'))

    delivery = str(cfg.get('delivery') or 'auto')
    outbox_dir = str(cfg.get('outbox_dir') or '').strip()
    if delivery in ('auto', 'outbox_drop'):
        if not outbox_dir:
            checks.append(_check('发件箱目录', 'warn', '未配置（auto 模式将回退命令行/默认程序）'))
        elif not os.path.isdir(outbox_dir):
            checks.append(_check('发件箱目录', 'fail', '目录不存在：%s' % outbox_dir,
                                 '请填写 Foxmail 实际存储目录'))
        elif _outbox_is_proprietary(outbox_dir):
            checks.append(_check('发件箱目录', 'warn',
                                 'Foxmail 私有存储格式（out.box/out.indx），不支持直接投放 .eml',
                                 '请使用“命令行投递”或路径二 GUI 自动化'))
        elif _looks_like_account_root(outbox_dir):
            checks.append(_check('发件箱目录', 'fail',
                                 '这是 Foxmail 账号根目录，不是发件箱：%s' % outbox_dir,
                                 '复制到该目录不会进入发件箱；请改用“用 SMTP 直接发送”或路径二'))
        else:
            checks.append(_check('发件箱目录', 'pass', '可投放：%s' % outbox_dir))

    keys = str(cfg.get('trigger_key') or 'F4')
    parsed = win_utils.parse_hotkey(keys)
    checks.append(_check('触发按键', 'pass' if parsed else 'warn',
                         '已配置：%s' % keys,
                         '' if parsed else '按键无效，可改为 F4/F5/Ctrl+Enter 或 none'))

    foxmail_windows = win_utils.list_foxmail_windows('foxmail') if sys.platform == 'win32' else []
    checks.append(_check('Foxmail 窗口', 'pass' if foxmail_windows else 'warn',
                         '已打开 %d 个 Foxmail 窗口' % len(foxmail_windows) if foxmail_windows else '未检测到已打开的 Foxmail 窗口',
                         '' if foxmail_windows else '触发收发前需先启动并登录 Foxmail'))

    data_dirs = win_utils.find_foxmail_data_dirs() if deep else []
    if deep:
        proprietary = [item['path'] for item in data_dirs if item['has_proprietary_outbox']]
        checks.append(_check('Foxmail 数据目录', 'pass' if data_dirs else 'warn',
                             '；'.join('%s%s' % (item['path'], '（私有格式）' if item['has_proprietary_outbox'] else '')
                                      for item in data_dirs) or '未探测到',
                             '' if not proprietary else '私有格式目录不能直接放入 .eml，请走命令行/路径二'))

    existing = list_emls(eml_dir) if eml_dir else []
    checks.append(_check('已生成 EML', 'pass', '共 %d 个' % len(existing)))

    ok = not any(item['status'] == 'fail' for item in checks)
    return {'path': 'path1', 'ok': ok, 'checks': checks,
            'detected': {'foxmail_exe': exe, 'data_dirs': data_dirs,
                         'eml_dir': eml_dir, 'eml_count': len(existing)}}
