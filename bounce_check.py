# -*- coding: utf-8 -*-
"""发送后 IMAP 退信（DSN）检查。

部分邮箱（如 QQ 邮箱）对不存在的收件域名会先接受 SMTP 投递，再由邮件
系统异步返回退信通知（multipart/report + message/delivery-status）。
此时 smtplib.sendmail 不会报错，程序只能登录发件邮箱 INBOX 拉取退信，
解析 ``Final-Recipient`` / ``Status`` / ``Diagnostic-Code``，把对应收件
人标记为发送失败并给出原因。

凭据复用主 SMTP 账号/授权码，不新增、不打印密码。
"""
import email
import email.policy
import imaplib
import re
import time

import foxmail_sync

_EMAIL_RE = re.compile(r'[\w.+-]+@[\w.-]+')
_CODE_RE = re.compile(r'\b([45]\d{2})\b')
_STATUS_RE = re.compile(r'^\s*([245]\.\d{1,3}\.\d{1,3})\s*$')
_INTERNALDATE_RE = re.compile(r'INTERNALDATE "([^"]+)"', re.IGNORECASE)

_MSG_UNKNOWN_DOMAIN = '收件人邮箱所属域名不存在（无 MX 记录），邮件无法送达'
_MSG_USER_UNKNOWN = '收件人邮箱不存在，邮件无法送达'
_MSG_MAILBOX_FULL = '收件人邮箱已满，无法接收邮件'
_MSG_REJECTED = '收件服务器拒绝了该邮件'
_MSG_DEFERRED = '收件服务器暂时无法接收，稍后会自动重试'
_MSG_UNKNOWN = '邮件被收件服务器退回'


def _extract_email(value):
    match = _EMAIL_RE.search(str(value or ''))
    return match.group(0).lower() if match else ''


def _recipient_set(recipients):
    found = set()
    for item in recipients or []:
        address = _extract_email(item)
        if address:
            found.add(address)
    return found


def _header_text(part, name):
    try:
        value = part.get(name)
    except Exception:
        value = None
    return str(value or '').strip()


def _classify(status, diagnostic):
    text = ('%s %s' % (status, diagnostic)).lower()
    if 'no mx record' in text or 'mx record' in text or status.startswith('5.1.2'):
        return 'unknown_domain', _MSG_UNKNOWN_DOMAIN
    if status.startswith('5.1.1') or 'user unknown' in text or 'mailbox not found' in text:
        return 'user_unknown', _MSG_USER_UNKNOWN
    if status.startswith('5.2.2') or 'mailbox full' in text or 'quota' in text:
        return 'mailbox_full', _MSG_MAILBOX_FULL
    if status.startswith('5.7'):
        return 'rejected', _MSG_REJECTED
    if status.startswith('4.'):
        return 'deferred', _MSG_DEFERRED
    if status.startswith('5.'):
        return 'rejected', _MSG_REJECTED
    return 'unknown', _MSG_UNKNOWN


def _status_code(status, diagnostic):
    match = _CODE_RE.search(diagnostic or '')
    if match:
        return int(match.group(1))
    status = (status or '').strip()
    if status:
        try:
            return int(status[0]) * 100
        except ValueError:
            pass
    return 0


def _dsn_blocks(part):
    """把 message/delivery-status 部分拆成 收件人状态 段列表。"""
    payload = part.get_payload()
    blocks = []
    if isinstance(payload, list):
        for item in payload:
            if hasattr(item, 'get'):
                blocks.append(item)
                continue
            text = item.decode('utf-8', 'replace') if isinstance(item, bytes) else str(item)
            blocks.extend(_parse_text_blocks(text))
        return blocks
    if isinstance(payload, str):
        return _parse_text_blocks(payload)
    return blocks


def _parse_text_blocks(text):
    blocks = []
    current = {}
    for line in str(text or '').splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
            continue
        if line[0] in ' \t':
            continue
        if ':' in line:
            key, value = line.split(':', 1)
            current[key.strip().lower()] = value.strip()
    if current:
        blocks.append(current)
    return blocks


def _get_header(block, name):
    if hasattr(block, 'get'):
        return _header_text(block, name)
    for key, value in (block or {}).items():
        if key.lower() == name.lower():
            return value
    return ''


def parse_bounce(raw, recipients):
    """解析退信原文，返回本次收件人中确实被退回的条目列表。"""
    targets = _recipient_set(recipients)
    if not targets or not raw:
        return []
    try:
        message = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception:
        return []

    failures = []
    seen = set()
    for part in message.walk():
        if part.get_content_type() != 'message/delivery-status':
            continue
        for block in _dsn_blocks(part):
            recipient = _extract_email(
                _get_header(block, 'Final-Recipient')
                or _get_header(block, 'Original-Recipient'))
            action = _get_header(block, 'Action').strip().lower()
            status = _get_header(block, 'Status').strip()
            diagnostic = _get_header(block, 'Diagnostic-Code').strip()
            if not recipient or recipient not in targets or recipient in seen:
                continue
            if action and action not in ('failed', 'delayed'):
                continue
            category, message_cn = _classify(status, diagnostic)
            seen.add(recipient)
            failures.append({
                'email': recipient,
                'category': category,
                'message_cn': message_cn,
                'code': _status_code(status, diagnostic),
                'status': status,
                'reason': diagnostic or status or message_cn,
            })
    if not failures:
        failures = _parse_text_fallback(message, targets, seen)
    return failures


_BOUNCE_HINTS = (
    'no mx', 'mx record', '域名不存在', '无法送达', '退信', '投递失败',
    'undelivered', 'delivery failed', 'delivery status notification',
    'returned mail', 'mail delivery failed',
)


def _text_content(message):
    chunks = []
    for part in message.walk():
        if part.get_content_type() != 'text/plain':
            continue
        try:
            chunks.append(str(part.get_content()))
        except Exception:
            payload = part.get_payload(decode=True)
            if payload:
                chunks.append(payload.decode('utf-8', 'replace'))
    return '\n'.join(chunks)


def _parse_text_fallback(message, targets, seen):
    """部分邮箱的退信只有纯文本正文，没有 message/delivery-status 段。"""
    text = _text_content(message)
    low = text.lower()
    if not text or not any(hint in low for hint in _BOUNCE_HINTS):
        return []
    failures = []
    for address in sorted(targets - seen):
        if address not in low:
            continue
        category, message_cn = _classify('', text)
        code = _status_code('', text)
        if not code:
            code = 450 if category == 'deferred' else 550
        failures.append({
            'email': address,
            'category': category,
            'message_cn': message_cn,
            'code': code,
            'status': '',
            'reason': text.strip()[:500],
        })
    return failures


def _imap_settings(config):
    config = config or {}
    smtp_server = str(config.get('smtp_server') or '').strip().lower()
    host = str(config.get('bounce_imap_host') or '').strip()
    if not host and smtp_server:
        host = foxmail_sync.IMAP_HOST_OVERRIDES.get(smtp_server)
        if not host and smtp_server.startswith('smtp.'):
            host = 'imap.' + smtp_server[5:]
    try:
        port = int(config.get('bounce_imap_port') or 993)
    except Exception:
        port = 993
    try:
        timeout = float(config.get('bounce_imap_timeout') or 10)
    except Exception:
        timeout = 10.0
    return {
        'timeout': timeout,
        'host': host,
        'port': port,
        'ssl': bool(config.get('bounce_imap_ssl', True)),
        'user': foxmail_sync._smtp_user(config),
        'password': str(config.get('smtp_password') or ''),
        'folder': str(config.get('bounce_imap_folder') or 'INBOX').strip() or 'INBOX',
    }


def _safe_message(text, password):
    text = str(text or '')
    if password:
        text = text.replace(password, '******')
    return text


def _message_time(prefix):
    match = _INTERNALDATE_RE.search(prefix or '')
    if not match:
        return None
    raw = match.group(1)
    try:
        parsed = email.utils.parsedate_to_datetime(raw)
    except Exception:
        return None
    if parsed is None:
        return None
    try:
        return parsed.timestamp()
    except Exception:
        return None


def _fetch_raw(conn, num, query='(BODY.PEEK[])'):
    _typ, data = conn.fetch(num, query)
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2:
            return item[0], item[1]
    return b'', b''


def _scan_once(conn, folder, settings, targets, since_ts):
    failures = []
    try:
        conn.select(folder, readonly=True)
    except Exception:
        return failures
    date_arg = time.strftime('%d-%b-%Y', time.localtime(since_ts))
    try:
        _typ, data = conn.search(None, 'SINCE', date_arg)
    except Exception:
        return failures
    ids = []
    for chunk in data or []:
        if isinstance(chunk, bytes):
            chunk = chunk.decode('utf-8', 'replace')
        ids.extend(str(chunk).split())
    for num in ids:
        prefix, raw = _fetch_raw(conn, num)
        stamp = _message_time(prefix.decode('utf-8', 'replace')
                              if isinstance(prefix, bytes) else prefix)
        if stamp is not None and stamp < since_ts:
            continue
        if isinstance(raw, str):
            raw = raw.encode('utf-8', 'replace')
        for item in parse_bounce(raw, targets):
            if item['email'] not in [f['email'] for f in failures]:
                failures.append(item)
    return failures


def monitor_bounces(config, recipients, since_ts=None, timeout=None,
                    interval=None, connection_factory=None, on_failures=None):
    """后台轮询退信（供 daemon 线程调用），发现新退信时回调 on_failures。

    与 check_bounces 的区别：不用于发送请求内同步等待，而是在发送完成后
    持续观察 INBOX；默认总时长 300 秒、间隔 30 秒，可在配置中调整。
    """
    config = config or {}
    if since_ts is None:
        since_ts = time.time()
    if timeout is None:
        try:
            timeout = float(config.get('bounce_monitor_seconds', 300) or 0)
        except Exception:
            timeout = 300.0
    if interval is None:
        try:
            interval = float(config.get('bounce_monitor_interval', 30) or 0)
        except Exception:
            interval = 30.0
    deadline = time.time() + max(timeout, 0)
    found = []
    seen = set()
    last = {}
    while True:
        last = check_bounces(config, recipients, since_ts=since_ts,
                             timeout=0, interval=0,
                             connection_factory=connection_factory)
        if last.get('skipped') and not last.get('attempted'):
            return {'attempted': False, 'skipped': True, 'checked': 0,
                    'failures': [], 'message': last.get('message', '')}
        fresh = []
        for item in last.get('failures') or []:
            email = str(item.get('email') or '').lower()
            if email and email not in seen:
                seen.add(email)
                fresh.append(item)
        if fresh:
            found.extend(fresh)
            if on_failures is not None:
                try:
                    on_failures(list(found))
                except Exception:
                    pass
        if time.time() >= deadline:
            break
        time.sleep(max(interval, 0.1))
    return {
        'attempted': True,
        'skipped': False,
        'checked': int(last.get('checked') or 0),
        'failures': found,
        'message': ('发现 %d 个退信收件人' % len(found)) if found else '未检查到退信',
    }


def check_bounces(config, recipients, since_ts=None, timeout=None,
                  interval=None, connection_factory=None):
    """登录发件邮箱 INBOX，轮询解析退信。

    返回 ``{attempted, skipped, checked, failures, message}``；
    ``failures`` 中每项含 ``email/category/message_cn/code/reason``。
    未配置凭据时不会建立连接，也不会返回密码。
    """
    config = config or {}
    settings = _imap_settings(config)
    result = {'attempted': False, 'skipped': False, 'checked': 0,
              'failures': [], 'message': ''}
    if not settings['host'] or not settings['user'] or not settings['password']:
        result['skipped'] = True
        result['message'] = '未配置 IMAP 账号或密码/授权码，未检查退信'
        return result

    targets = _recipient_set(recipients)
    if not targets:
        result['skipped'] = True
        result['message'] = '没有需要检查的收件人'
        return result

    now = time.time()
    if since_ts is None:
        since_ts = now - 3600
    if timeout is None:
        try:
            timeout = float(config.get('bounce_check_timeout', 8) or 0)
        except Exception:
            timeout = 8.0
    if interval is None:
        try:
            interval = float(config.get('bounce_check_interval', 2) or 0)
        except Exception:
            interval = 2.0

    folder = settings['folder']
    conn = None
    try:
        conn = foxmail_sync._connect(settings, connection_factory)
        conn.login(settings['user'], settings['password'])
        deadline = time.time() + max(timeout, 0)
        while True:
            result['checked'] += 1
            failures = _scan_once(conn, folder, settings, targets, since_ts)
            result['attempted'] = True
            if failures:
                result['failures'] = failures
                break
            if time.time() >= deadline:
                break
            time.sleep(max(interval, 0.1))
        if result['failures']:
            result['message'] = '发现 %d 个退信收件人' % len(result['failures'])
        else:
            result['message'] = '未检查到退信'
        return result
    except Exception as exc:
        result['attempted'] = True
        result['message'] = '退信检查失败：%s' % _safe_message(exc, settings['password'])
        return result
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass
