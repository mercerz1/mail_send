# -*- coding: utf-8 -*-
"""按文件名标记识别半成品文件类型。

- IPQC 测试文件：包含 ``-IPQC送样_``
- 大货生产文件：包含 ``-时点分送样_``
"""
import re

IPQC_MARKER = '-IPQC送样_'
BULK_MARKER = '-时点分送样_'

# 现场非嵌套文件以 “-IPQC送样.xlsx” 结尾，标记后没有下划线；同样识别。
_IPQC_END_RE = re.compile(r'-IPQC送样\.(?:XLSX?|XLS)$')
_BULK_END_RE = re.compile(r'-时点分送样\.(?:XLSX?|XLS)$')

TYPE_IPQC = 'ipqc'
TYPE_BULK = 'bulk'

LABELS = {
    TYPE_IPQC: 'IPQC 测试文件',
    TYPE_BULK: '大货生产文件',
}


def _normalize(name):
    text = str(name or '')
    for source, target in (('－', '-'), ('—', '-'), ('–', '-'), ('＿', '_')):
        text = text.replace(source, target)
    return text.upper()


def detect_file_type(name):
    """返回 ``ipqc`` / ``bulk`` / 空字符串；两类标记同时存在时按 IPQC。"""
    text = _normalize(name)
    if IPQC_MARKER in text or _IPQC_END_RE.search(text):
        return TYPE_IPQC
    if BULK_MARKER in text or _BULK_END_RE.search(text):
        return TYPE_BULK
    return ''


def file_type_label(file_type):
    return LABELS.get(str(file_type or '').lower(), '')
