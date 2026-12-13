# -*- coding: utf-8 -*-
"""半成品文件夹按本地日期归档。

点击「整理文件」时：
1. 在文件夹中创建以今天命名的日期文件夹（``YYYY-MM-DD``）；
2. 把文件夹根目录中的普通文件移入该日期文件夹；
3. 把根目录中属于更早日期的日期文件夹移入对应月份文件夹
   （``YYYY-MM``）。

只处理根目录的普通文件，不递归子目录；重名文件追加序号，不覆盖。
"""
import os
import re
from datetime import datetime

_DATE_DIR_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _unique_path(directory, name):
    base, ext = os.path.splitext(name)
    candidate = os.path.join(directory, name)
    index = 1
    while os.path.exists(candidate):
        candidate = os.path.join(directory, '%s (%d)%s' % (base, index, ext))
        index += 1
    return candidate


def organize(folder, now=None):
    """按日期整理半成品文件夹，返回操作摘要。"""
    folder = str(folder or '').strip()
    if not folder:
        return {'success': False, 'message': '未配置半成品文件夹'}
    if not os.path.isdir(folder):
        return {'success': False, 'message': '半成品文件夹不存在：%s' % folder}

    current = now or datetime.now()
    date_folder = current.strftime('%Y-%m-%d')
    date_dir = os.path.join(folder, date_folder)
    os.makedirs(date_dir, exist_ok=True)

    archived = []
    try:
        entries = sorted(os.listdir(folder))
    except OSError as exc:
        return {'success': False, 'message': '读取文件夹失败：%s' % exc}

    # 1. 把更早日期的日期文件夹迁入其所属月份文件夹。
    for name in entries:
        if name == date_folder or not _DATE_DIR_RE.match(name):
            continue
        source = os.path.join(folder, name)
        if not os.path.isdir(source):
            continue
        month_dir = os.path.join(folder, name[:7])
        os.makedirs(month_dir, exist_ok=True)
        target = _unique_path(month_dir, name)
        try:
            os.replace(source, target)
        except OSError:
            continue
        archived.append(name)

    # 2. 把根目录普通文件移入今天的日期文件夹。
    moved = 0
    moved_names = []
    for name in sorted(os.listdir(folder)):
        source = os.path.join(folder, name)
        if not os.path.isfile(source):
            continue
        target = _unique_path(date_dir, name)
        try:
            os.replace(source, target)
        except OSError:
            continue
        moved += 1
        moved_names.append(name)

    return {
        'success': True,
        'folder': folder,
        'date_folder': date_folder,
        'moved': moved,
        'moved_files': moved_names,
        'archived': archived,
        'message': '已把 %d 个文件归入 %s；迁入月度文件夹 %d 个'
                   % (moved, date_folder, len(archived)),
    }
