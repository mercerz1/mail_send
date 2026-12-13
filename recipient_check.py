# -*- coding: utf-8 -*-
"""发送前收件人校验（参考 Foxmail/Outlook 的收件人提示机制）。

主流邮件客户端在发送前会对收件人做语法与域名可达性检查：域名不存在时
直接提示该地址无效，而不是把邮件交给服务器后再等异步退信。本模块复用
操作系统解析器（内网 DNS 同样生效）检查收件域名；只有明确的“域名不存在”
才会阻止发送，DNS 超时/临时故障一律放行，避免误伤内网邮件。
"""
import re
import socket
import threading
import time

import contacts_store

_EMAIL_DOMAIN_RE = re.compile(r'[\w.+-]+@([\w.-]+)')
_NXDOMAIN_CODES = {
    getattr(socket, 'EAI_NONAME', -2),
    getattr(socket, 'EAI_NODATA', -5),
    11001,  # WSAHOST_NOT_FOUND
    11004,  # WSANO_DATA
}
_TEMPORARY_CODES = {
    getattr(socket, 'EAI_AGAIN', -3),
    11002,  # WSATRY_AGAIN
}

_CACHE = {}
_CACHE_TTL = 600.0
_CACHE_LOCK = threading.Lock()

_MESSAGE_UNKNOWN_DOMAIN = '收件人邮箱所属域名不存在或无法解析，邮件无法送达'
_MESSAGE_INVALID_SYNTAX = '收件人邮箱地址格式不正确'


def _domain_of(email):
    match = _EMAIL_DOMAIN_RE.search(str(email or '').strip())
    if not match:
        return ''
    return match.group(1).lower().rstrip('.')


def _resolve(domain, timeout, resolver):
    """带超时的域名解析；返回 ('ok'|'nxdomain'|'temporary'|'error'|'timeout', detail)。"""
    box = {}

    def worker():
        try:
            resolver(domain)
            box['status'] = 'ok'
        except socket.gaierror as exc:
            code = getattr(exc, 'errno', None) or getattr(exc, 'args', [None])[0]
            if code in _NXDOMAIN_CODES or code in (socket.EAI_NONAME,):
                box['status'] = 'nxdomain'
            elif code in _TEMPORARY_CODES:
                box['status'] = 'temporary'
            else:
                box['status'] = 'error'
            box['detail'] = str(exc)
        except Exception as exc:
            box['status'] = 'error'
            box['detail'] = str(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(max(timeout, 0))
    if thread.is_alive():
        return 'timeout', ''
    return box.get('status', 'error'), box.get('detail', '')


def _domain_status(domain, timeout, resolver):
    now = time.time()
    with _CACHE_LOCK:
        cached = _CACHE.get(domain)
    if cached and cached[0] > now:
        return cached[1]
    status, detail = _resolve(domain, timeout, resolver)
    with _CACHE_LOCK:
        _CACHE[domain] = (now + _CACHE_TTL, (status, detail))
    return status, detail


def check_recipients(emails, timeout=2.0, resolver=None, use_cache=True):
    """检查收件人列表，返回 ``{valid, invalid, checked_domains}``。

    只有 ``nxdomain``（域名不存在）与语法错误会进入 ``invalid``；
    解析超时、临时 DNS 故障不阻止发送。
    """
    resolver = resolver or socket.getaddrinfo
    valid = []
    invalid = []
    checked = set()
    statuses = {}
    for raw in emails or []:
        email = str(raw or '').strip()
        if not email:
            continue
        if not contacts_store.is_valid_email(email):
            invalid.append({
                'email': email,
                'category': 'invalid_syntax',
                'message_cn': _MESSAGE_INVALID_SYNTAX,
                'code': 550,
                'reason': _MESSAGE_INVALID_SYNTAX,
            })
            continue
        domain = _domain_of(email)
        if not domain:
            invalid.append({
                'email': email,
                'category': 'invalid_syntax',
                'message_cn': _MESSAGE_INVALID_SYNTAX,
                'code': 550,
                'reason': _MESSAGE_INVALID_SYNTAX,
            })
            continue
        if domain not in statuses:
            if use_cache:
                statuses[domain] = _domain_status(domain, timeout, resolver)
            else:
                statuses[domain] = _resolve(domain, timeout, resolver)
            checked.add(domain)
        status, detail = statuses[domain]
        if status == 'nxdomain':
            invalid.append({
                'email': email,
                'category': 'unknown_domain',
                'message_cn': _MESSAGE_UNKNOWN_DOMAIN,
                'code': 550,
                'reason': detail or 'DNS: domain not found',
            })
            continue
        valid.append(email)
    return {'valid': valid, 'invalid': invalid,
            'checked_domains': len(checked)}


def filter_entries(entries, valid_emails):
    """按邮箱保留完整条目（姓名 厂别 <邮箱>），用于 To/Cc 头。"""
    allowed = {str(item or '').lower() for item in valid_emails or []}
    kept = []
    for entry in entries or []:
        email = contacts_store.entry_email(entry).lower()
        if email in allowed:
            kept.append(entry)
    return kept
