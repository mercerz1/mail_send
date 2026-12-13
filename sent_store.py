# -*- coding: utf-8 -*-
"""已发送文件指纹存储。

- 文件：data/sent_files.json（UTF-8 JSON）
- 指纹：SHA-256，分块读取；成功发送过的文件用于去重
- 线程安全：进程内锁；原子写入 temp + os.replace
- 不记录任何密码/授权码字段
"""
import hashlib
import json
import os
import sys
import threading
import uuid
from datetime import datetime

MAX_RECORDS = 5000
CHUNK_SIZE = 64 * 1024
_LOCK = threading.RLock()
_FINGERPRINT_CACHE = {}


def _app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


SENT_FILE = os.path.join(_app_dir(), 'data', 'sent_files.json')


def _empty():
    return {'version': 1, 'records': []}


def _load():
    if not os.path.isfile(SENT_FILE):
        return _empty()
    try:
        with open(SENT_FILE, 'r', encoding='utf-8-sig') as handle:
            data = json.load(handle)
    except Exception:
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    data.setdefault('version', 1)
    if not isinstance(data.get('records'), list):
        data['records'] = []
    return data


def _save(data):
    os.makedirs(os.path.dirname(SENT_FILE), exist_ok=True)
    tmp_path = SENT_FILE + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(tmp_path, SENT_FILE)


def fingerprint_file(path):
    """返回 sha256:<hex>；文件不存在或读取失败返回空字符串。"""
    path = str(path or '')
    if not path or not os.path.isfile(path):
        return ''
    try:
        stat = os.stat(path)
        cache_key = (os.path.abspath(path), stat.st_size, stat.st_mtime_ns)
        cached = _FINGERPRINT_CACHE.get(cache_key)
        if cached:
            return cached
        digest = hashlib.sha256()
        with open(path, 'rb') as handle:
            while True:
                chunk = handle.read(CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
        fingerprint = 'sha256:' + digest.hexdigest()
        if len(_FINGERPRINT_CACHE) > 256:
            _FINGERPRINT_CACHE.clear()
        _FINGERPRINT_CACHE[cache_key] = fingerprint
        return fingerprint
    except Exception:
        return ''


def _clean_addrs(value):
    return [str(item).strip() for item in (value or []) if str(item).strip()]


def mark_sent(file_path, factory, to_addrs, cc_addrs, subject, body,
              body_html, mode, status='success', message='', failures=None):
    """追加一条已发送文件记录；新记录置于末尾，返回该记录。"""
    path = str(file_path or '')
    status = str(status or 'success')
    record = {
        'sent_id': 's_' + uuid.uuid4().hex[:12],
        'fingerprint': fingerprint_file(path),
        'file_name': os.path.basename(path),
        'file_size': os.path.getsize(path) if os.path.isfile(path) else 0,
        'factory': str(factory or ''),
        'to': _clean_addrs(to_addrs),
        'cc': _clean_addrs(cc_addrs),
        'subject': str(subject or ''),
        'body': str(body or ''),
        'body_html': str(body_html or ''),
        'mode': str(mode or ''),
        'status': status,
        'sent_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'message': str(message or ''),
        'failures': list(failures or []),
    }
    with _LOCK:
        data = _load()
        data['records'].append(record)
        if len(data['records']) > MAX_RECORDS:
            data['records'] = data['records'][-MAX_RECORDS:]
        try:
            _save(data)
        except Exception:
            pass
    return record


def apply_bounce_failures(sent_id, failures):
    """把异步退信合并进已发送记录；全部退信时改为 failed，否则 partial。"""
    sent_id = str(sent_id or '')
    if not sent_id:
        return None
    with _LOCK:
        data = _load()
        record = None
        for item in data.get('records', []):
            if item.get('sent_id') == sent_id:
                record = item
                break
        if record is None:
            return None
        existing = {str(f.get('email') or '').lower()
                    for f in record.get('failures') or []}
        added = []
        for failure in failures or []:
            email = str(failure.get('email') or '').strip()
            if not email or email.lower() in existing:
                continue
            existing.add(email.lower())
            added.append({
                'email': email,
                'category': failure.get('category') or 'unknown',
                'message_cn': failure.get('message_cn') or '邮件被收件服务器退回',
                'code': failure.get('code') or 0,
                'reason': failure.get('reason') or '',
            })
        if not added:
            return record
        record['failures'] = list(record.get('failures') or []) + added
        recipients = {addr.lower() for addr in
                      (record.get('to') or []) + (record.get('cc') or [])}
        failed = {f['email'].lower() for f in record['failures']}
        delivered = len(recipients - failed)
        if recipients and delivered <= 0:
            record['status'] = 'failed'
        else:
            record['status'] = 'partial'
        details = '；'.join(
            '%s（%s）' % (f['email'], f.get('message_cn') or f.get('reason') or '退信')
            for f in added)
        record['message'] = ('%s；收到退信：%s' % (record.get('message') or '', details)).strip('；')
        try:
            _save(data)
        except Exception:
            pass
        return record


def is_sent(fingerprint):
    """仅当存在成功记录时返回 True；部分成功不隐藏文件。"""
    fingerprint = str(fingerprint or '')
    if not fingerprint:
        return False
    with _LOCK:
        data = _load()
    return any(item.get('fingerprint') == fingerprint and item.get('status') == 'success'
               for item in data.get('records', []))


def find(sent_id):
    sent_id = str(sent_id or '')
    if not sent_id:
        return None
    with _LOCK:
        data = _load()
    for item in data.get('records', []):
        if item.get('sent_id') == sent_id:
            return item
    return None


def list_records(limit=200):
    """返回新→旧的发送记录。"""
    with _LOCK:
        data = _load()
    records = list(data.get('records', []))
    records.reverse()
    try:
        limit = max(1, int(limit or 200))
    except Exception:
        limit = 200
    return records[:limit]
