# -*- coding: utf-8 -*-
"""操作日志与已发送邮件记录模块。

- 文件：logs/operation.jsonl、logs/sent_records.jsonl（UTF-8、JSON Lines）
- 线程安全：进程内写锁；单文件超过 5MB 自动轮转为 .1
- 读取：按行倒序取最近 N 条，坏行自动跳过
- 日志只记录业务字段，不记录密码等敏感内容
"""
import json
import os
import sys
import threading
from collections import deque
from datetime import datetime

MAX_BYTES = 5 * 1024 * 1024
_LOCK = threading.Lock()


def _app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


LOG_DIR = os.path.join(_app_dir(), 'logs')
OP_LOG = os.path.join(LOG_DIR, 'operation.jsonl')
SENT_LOG = os.path.join(LOG_DIR, 'sent_records.jsonl')


def _rotate(path):
    try:
        if os.path.exists(path) and os.path.getsize(path) >= MAX_BYTES:
            backup = path + '.1'
            if os.path.exists(backup):
                os.remove(backup)
            os.replace(path, backup)
    except Exception:
        pass


def _append(path, record):
    """追加一条 JSON 记录；失败返回 False，不向业务层抛异常。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, separators=(',', ':'))
        with _LOCK:
            _rotate(path)
            with open(path, 'a', encoding='utf-8') as handle:
                handle.write(line + '\n')
        return True
    except Exception:
        return False


def log_event(action, status='success', **fields):
    """写一条操作日志。fields 中值为 None 的字段自动省略。"""
    record = {
        'ts': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'action': str(action),
        'status': str(status or 'success'),
    }
    for key, value in fields.items():
        if value is not None:
            record[key] = value
    return _append(OP_LOG, record)


def record_sent(mode, factory, to_addrs, cc_addrs, subject, attachment,
                success, message, **extra):
    """记录一次实际发送（或自动化发送）的结果。"""
    to_addrs = [str(a).strip() for a in (to_addrs or []) if str(a).strip()]
    cc_addrs = [str(a).strip() for a in (cc_addrs or []) if str(a).strip()]
    record = {
        'ts': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'mode': str(mode or ''),
        'factory': str(factory or ''),
        'to': to_addrs,
        'cc': cc_addrs,
        'recipients': to_addrs + cc_addrs,
        'subject': str(subject or ''),
        'attachment': str(attachment or ''),
        'success': bool(success),
        'status': str(extra.get('status') or ('success' if success else 'failed')),
        'message': str(message or ''),
    }
    for key, value in extra.items():
        if value is not None and key not in record:
            record[key] = value
    _append(SENT_LOG, record)
    # extra 可能带有 status/sent_id 等字段；status/mode 等已由上面显式传入，
    # 不能再作为关键字参数转发给 log_event，否则会重复绑定并导致发送接口 500。
    reserved = {'to', 'cc', 'mode', 'factory', 'subject',
                'attachment', 'message', 'status'}
    log_fields = {k: v for k, v in extra.items() if k not in reserved}
    try:
        log_event('mail_sent', 'success' if success else 'fail',
                  mode=mode, factory=factory, to=to_addrs, cc=cc_addrs,
                  subject=subject, attachment=attachment, message=message,
                  **log_fields)
    except Exception:
        # 审计日志失败不影响实际发送结果。
        pass
    return record


def _tail(path, limit):
    if not os.path.isfile(path):
        return []
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as handle:
            lines = deque(handle, maxlen=max(1, int(limit or 200)))
    except Exception:
        return []
    records = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:
            continue
        if isinstance(item, dict):
            records.append(item)
    records.reverse()
    return records


def read_events(kind='operation', limit=200):
    """读取最近日志；kind=operation|sent，返回新→旧。"""
    path = SENT_LOG if str(kind).lower() == 'sent' else OP_LOG
    return _tail(path, limit)


def stats():
    """返回两类日志文件是否存在及大小，便于管理页展示。"""
    result = {}
    for name, path in (('operation', OP_LOG), ('sent', SENT_LOG)):
        try:
            result[name] = {
                'path': path,
                'exists': os.path.isfile(path),
                'size': os.path.getsize(path) if os.path.isfile(path) else 0,
            }
        except Exception:
            result[name] = {'path': path, 'exists': False, 'size': 0}
    return result
