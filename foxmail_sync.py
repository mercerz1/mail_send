# -*- coding: utf-8 -*-
"""把 SMTP 已发送邮件同步到 Foxmail「已发送」（IMAP APPEND）。

Foxmail 使用 IMAP 账号时，客户端会把服务器「已发送」文件夹中的邮件
显示在本地已发送列表。主 SMTP 直发的邮件不会经过 Foxmail，因此发送
成功后需要把同一封 MIME 原文 APPEND 到服务器已发送文件夹。

凭据复用主 SMTP 的账号/密码（授权码），不新增、不打印密码。
"""
import imaplib
import re
import time

IMAP_HOST_OVERRIDES = {
    'smtp.qq.com': 'imap.qq.com',
    'smtp.exmail.qq.com': 'imap.exmail.qq.com',
    'smtp.163.com': 'imap.163.com',
    'smtp.126.com': 'imap.126.com',
    'smtp.gmail.com': 'imap.gmail.com',
    'smtp.office365.com': 'outlook.office365.com',
    'smtp-mail.outlook.com': 'outlook.office365.com',
}

SENT_FOLDER_NAMES = {
    'sent', 'sent messages', 'sent items', 'sent mail',
    '已发送', '已发送邮件', '已发送消息',
}

_LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\)\s+"(?P<delim>[^"]*)"\s+(?P<name>.+)$')


def _smtp_user(config):
    user = str((config or {}).get('smtp_user') or '').strip()
    if user:
        return user
    from_addr = str((config or {}).get('from_addr') or '').strip()
    match = re.search(r'[\w.+-]+@[\w.-]+', from_addr)
    return match.group(0) if match else ''


def imap_settings(config):
    """归一化 IMAP 同步配置；密码仅用于登录，不对外暴露。"""
    config = config or {}
    smtp_server = str(config.get('smtp_server') or '').strip().lower()
    host = str(config.get('foxmail_imap_host') or '').strip()
    if not host and smtp_server:
        host = IMAP_HOST_OVERRIDES.get(smtp_server)
        if not host and smtp_server.startswith('smtp.'):
            host = 'imap.' + smtp_server[5:]
    try:
        port = int(config.get('foxmail_imap_port') or 993)
    except Exception:
        port = 993
    ssl_on = bool(config.get('foxmail_imap_ssl', True))
    try:
        timeout = float(config.get('foxmail_imap_timeout') or 15)
    except Exception:
        timeout = 15.0
    return {
        'enabled': bool(config.get('foxmail_sync', True)),
        'host': host,
        'port': port,
        'ssl': ssl_on,
        'user': _smtp_user(config),
        'password': str(config.get('smtp_password') or ''),
        'folder': str(config.get('foxmail_imap_folder') or '').strip(),
        'timeout': timeout,
    }


def _folder_name(raw):
    name = raw.strip()
    if name.startswith('"') and name.endswith('"'):
        name = name[1:-1].replace('\\"', '"').replace('\\\\', '\\')
    return name


def find_sent_folder(conn, preferred=''):
    """在 IMAP 文件夹列表中定位已发送文件夹；优先用户指定值。"""
    preferred = str(preferred or '').strip()
    if preferred:
        return preferred
    try:
        _typ, rows = conn.list()
    except Exception:
        return ''
    folders = []
    for row in rows or []:
        if isinstance(row, bytes):
            row = row.decode('utf-8', 'replace')
        match = _LIST_RE.match(str(row).strip())
        if not match:
            continue
        flags = match.group('flags').lower()
        name = _folder_name(match.group('name'))
        folders.append((flags, name))
    for flags, name in folders:
        if '\\sent' in flags:
            return name
    for _flags, name in folders:
        if name.strip().lower() in SENT_FOLDER_NAMES:
            return name
    return ''


def _connect(settings, connection_factory=None):
    factory = connection_factory
    if factory is None:
        factory = imaplib.IMAP4_SSL if settings['ssl'] else imaplib.IMAP4
    return factory(settings['host'], settings['port'], timeout=settings['timeout'])


def _safe_message(text, password):
    text = str(text or '')
    if password:
        text = text.replace(password, '******')
    return text


def sync_sent(config, raw_message, connection_factory=None):
    """把邮件原文 APPEND 到已发送文件夹。

    返回 ``{attempted, success, skipped, folder, message}``；
    未启用或缺凭据时不会建立连接，也不会返回密码。
    """
    settings = imap_settings(config)
    if not settings['enabled']:
        return {'attempted': False, 'success': False, 'skipped': True,
                'folder': '', 'message': '未启用发送后同步 Foxmail 已发送'}
    if not raw_message:
        return {'attempted': False, 'success': False, 'skipped': True,
                'folder': '', 'message': '没有可同步的邮件原文'}
    if not settings['host']:
        return {'attempted': False, 'success': False, 'skipped': True,
                'folder': '', 'message': '未配置 IMAP 服务器，无法同步已发送'}
    if not settings['user'] or not settings['password']:
        return {'attempted': False, 'success': False, 'skipped': True,
                'folder': '',
                'message': '未配置 IMAP 账号或密码/授权码，未同步已发送'}
    conn = None
    try:
        conn = _connect(settings, connection_factory)
        conn.login(settings['user'], settings['password'])
        folder = find_sent_folder(conn, settings['folder'])
        if not folder:
            return {'attempted': True, 'success': False, 'skipped': False,
                    'folder': '', 'message': 'IMAP 中未找到已发送文件夹'}
        conn.append(folder, '(\\Seen)', imaplib.Time2Internaldate(time.time()),
                    raw_message)
        return {'attempted': True, 'success': True, 'skipped': False,
                'folder': folder, 'message': '已同步到 Foxmail 已发送（%s）' % folder}
    except Exception as exc:
        return {'attempted': True, 'success': False, 'skipped': False,
                'folder': '', 'message': 'IMAP 同步失败：%s'
                % _safe_message(exc, settings['password'])}
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass
