# -*- coding: utf-8 -*-
"""厂区名单与通讯录数据模块。

存储：data/contacts.json（UTF-8，原子写入）
结构：
{
  "version": 1,
  "updated_at": "...",
  "factories": [
    {"id": "f_xxx", "name": "J6-1", "recipients": ["a@x.com"], "cc": ["b@x.com"], "note": ""}
  ],
  "address_book": [
    {"id": "c_xxx", "name": "张三", "email": "a@x.com", "department": "质量部",
     "factory": "J6-1", "role": "收件人", "note": ""}
  ]
}

邮箱统一按标准地址校验；页面输入支持换行、逗号、分号（含中文标点）分隔，
保存时归一化为去重后的地址数组，避免长文本符号错误。
"""
import json
import os
import re
import sys
import threading
import uuid
from datetime import datetime

import recipient_index

_LOCK = threading.RLock()
_INDEX_CACHE = {'key': None, 'index': None}

EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
EMAIL_TOKEN_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+"
)
ANGLE_EMAIL_RE = re.compile(r"<([^<>]*)>")
ANGLE_SEGMENT_RE = re.compile(r"<[^<>]*>")
SEPARATOR_RE = re.compile(r"[\s,，;；]+")
ENTRY_SPLIT_RE = re.compile(r"[,，;；、\n]+")


def _app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


DATA_DIR = os.path.join(_app_dir(), 'data')
CONTACTS_FILE = os.path.join(DATA_DIR, 'contacts.json')


def _empty():
    return {'version': 1, 'updated_at': '', 'factories': [], 'address_book': []}


def _normalize_aliases(value):
    """把别名规范为去重后的字符串列表，支持逗号/分号/换行分隔。"""
    if isinstance(value, str):
        items = re.split(r'[,，;；\n|]+', value)
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = []
    result = []
    seen = set()
    for item in items:
        alias = str(item or '').strip()
        if not alias:
            continue
        key = alias.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(alias)
    return result


def entry_email(entry):
    """从厂区条目（邮箱 / 显示名<邮箱> / 姓名 厂别 <邮箱>）提取纯邮箱地址。"""
    text = str(entry or '').strip()
    match = ANGLE_EMAIL_RE.search(text)
    if match:
        return match.group(1).strip().strip('"').strip("'").strip()
    return text.strip().strip('<>').strip('"').strip("'").strip()


def _canonical_entry(chunk):
    """把一段文本规范为可保存的条目，保留尖括号前的姓名/厂别。

    返回 (条目, 邮箱)；无法解析时条目为 None。
    """
    text = str(chunk or '').strip()
    if not text:
        return None, ''
    match = ANGLE_EMAIL_RE.search(text)
    if match:
        email = match.group(1).strip().strip('"').strip("'").strip()
        prefix = ' '.join(text[:match.start()].split())
    else:
        email = text.strip().strip('<>').strip('"').strip("'").strip()
        prefix = ''
    if not EMAIL_RE.match(email):
        return None, email
    if prefix:
        return '%s <%s>' % (prefix, email), email
    return email, email


def normalize_entries(value):
    """解析厂区收件人/抄送条目，保留“姓名 厂别 <邮箱>”中的姓名与厂别。

    返回 (去重后的条目列表, 无效片段列表)；条目可直接用于显示与导入通讯录，
    发送时再用 entry_email() 提取纯地址。
    """
    entries = []
    invalid = []
    seen = recipient_index.RecipientIndex()

    def _remember(entry, email):
        if not entry:
            if email and email not in invalid:
                invalid.append(email)
            return
        if seen.contains(email):
            return
        seen.add(entry, email)
        entries.append(entry)

    for raw in _raw_text_items(value):
        text = str(raw or '').replace('\r\n', '\n').replace('\r', '\n')
        for line in text.split('\n'):
            if not line.strip():
                continue
            for chunk in ENTRY_SPLIT_RE.split(line):
                chunk = chunk.strip()
                if not chunk:
                    continue
                matches = list(ANGLE_EMAIL_RE.finditer(chunk))
                if matches:
                    for index, match in enumerate(matches):
                        prefix = chunk[:match.start()].strip() if index == 0 else ''
                        candidate = ('%s %s' % (prefix, match.group(0))).strip()
                        entry, email = _canonical_entry(candidate)
                        _remember(entry, email)
                    continue
                for token in SEPARATOR_RE.split(chunk):
                    token = token.strip()
                    if not token or '@' not in token:
                        continue
                    entry, email = _canonical_entry(token)
                    _remember(entry, email)
    return entries, invalid


def _normalize(data):
    if not isinstance(data, dict):
        return _empty()
    data.setdefault('version', 1)
    data.setdefault('updated_at', '')
    if not isinstance(data.get('factories'), list):
        data['factories'] = []
    if not isinstance(data.get('address_book'), list):
        data['address_book'] = []
    for factory in data['factories']:
        factory['id'] = str(factory.get('id') or '')
        factory['name'] = str(factory.get('name') or '').strip()
        recipients, _ = normalize_entries(factory.get('recipients'))
        cc_entries, _ = normalize_entries(factory.get('cc'))
        seen = {entry_email(item).lower() for item in recipients}
        factory['recipients'] = recipients
        factory['cc'] = [item for item in cc_entries
                         if entry_email(item).lower() not in seen]
        factory['aliases'] = _normalize_aliases(factory.get('aliases'))
        nested_factories = parse_nested_factories(
            factory['name'], factory.get('nested_factories') or [])
        factory['nested_factories'] = nested_factories
        rules = parse_nested_rules(
            factory['name'], factory.get('nested_rules') or [])
        if nested_factories:
            main_key = _normalize_match_text(factory['name'])
            covered = {_normalize_match_text(item)
                       for rule in rules
                       if _normalize_match_text(rule.get('main')) == main_key
                       for item in rule.get('nested') or []}
            missing = [item for item in nested_factories
                       if _normalize_match_text(item) not in covered]
            if missing:
                rules.append({'main': factory['name'],
                              'nested': list(missing)})
        factory['nested_rules'] = rules
        factory['note'] = str(factory.get('note') or '')
    people = []
    seen_people = recipient_index.RecipientIndex()
    for person in data['address_book']:
        for key in ('id', 'name', 'email', 'department', 'factory', 'role', 'note'):
            person[key] = str(person.get(key) or '').strip()
        email_key = person.get('email', '')
        if email_key and seen_people.contains(email_key):
            continue
        if email_key:
            seen_people.add(person, email_key)
        people.append(person)
    data['address_book'] = people
    return data


def load():
    """读取数据文件；文件不存在或损坏时返回空结构。"""
    with _LOCK:
        if not os.path.isfile(CONTACTS_FILE):
            return _empty()
        try:
            with open(CONTACTS_FILE, 'r', encoding='utf-8-sig') as handle:
                return _normalize(json.load(handle))
        except Exception:
            return _empty()


def save(data):
    """原子写入数据文件。"""
    data = _normalize(data)
    data['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with _LOCK:
        os.makedirs(os.path.dirname(CONTACTS_FILE), exist_ok=True)
        temp = CONTACTS_FILE + '.tmp'
        try:
            with open(temp, 'w', encoding='utf-8') as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            os.replace(temp, CONTACTS_FILE)
        finally:
            if os.path.exists(temp):
                try:
                    os.remove(temp)
                except Exception:
                    pass
        _reset_index_cache()
    return data


def _contacts_key():
    try:
        stat = os.stat(CONTACTS_FILE)
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


def _reset_index_cache():
    """清空收件人索引缓存；数据文件保存后调用。"""
    with _LOCK:
        _INDEX_CACHE['key'] = None
        _INDEX_CACHE['index'] = None


def _index_entry(index, entry):
    if isinstance(entry, dict):
        email = entry.get('email')
        display = entry
    else:
        email = entry_email(entry)
        display = entry
    if email:
        index.add(display, email)


def build_recipient_index(data=None):
    """构建收件人索引；未传入数据时按文件 mtime/size 复用缓存。

    索引覆盖所有厂区的收件人、抄送和通讯录邮箱，邮箱比较不区分大小写。
    十万级数据下存在性判断为常数时间，重复请求不会重复解析 contacts.json。
    """
    if data is not None:
        index = recipient_index.RecipientIndex()
        for factory in data.get('factories') or []:
            for field in ('recipients', 'cc'):
                for entry in factory.get(field) or []:
                    _index_entry(index, entry)
        for person in data.get('address_book') or []:
            _index_entry(index, person)
        return index
    key = _contacts_key()
    if key is not None:
        with _LOCK:
            cached = _INDEX_CACHE.get('index')
            if cached is not None and _INDEX_CACHE.get('key') == key:
                return cached
    loaded = load()
    index = build_recipient_index(loaded)
    key = _contacts_key()
    if key is not None:
        with _LOCK:
            _INDEX_CACHE['key'] = key
            _INDEX_CACHE['index'] = index
    return index


def recipient_exists(email):
    """O(1) 判断邮箱是否已在任一厂区名单或通讯录中。"""
    return build_recipient_index().contains(email)


def dedupe_emails(values):
    """按邮箱精确去重，返回 ``(唯一列表, 重复列表)``，保持首次顺序。"""
    return recipient_index.dedupe_emails(values)


def ensure_file():
    """确保数据文件存在（首次启动时创建空结构）。"""
    if not os.path.isfile(CONTACTS_FILE):
        save(_empty())
    return CONTACTS_FILE


def _raw_text_items(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            if isinstance(item, str):
                yield item
            elif item is not None:
                yield str(item)


def _parse_emails(value):
    """解析邮箱文本/数组，优先提取尖括号内地址，返回 (有效, 无效)。"""
    valid = []
    invalid = []
    seen = recipient_index.RecipientIndex()

    def _remember(email):
        email = str(email or '').strip().strip('<>').strip('"').strip("'")
        if not email:
            return
        if not EMAIL_RE.match(email):
            if email not in invalid:
                invalid.append(email)
            return
        if seen.contains(email):
            return
        seen.add(email, email)
        valid.append(email)

    for raw in _raw_text_items(value):
        text = str(raw or '').replace('\r\n', '\n').replace('\r', '\n')
        for line in text.split('\n'):
            if not line.strip():
                continue
            # 先处理 <邮箱> / 用户名<邮箱>，避免空白切分把显示名和地址拆散
            for match in ANGLE_EMAIL_RE.finditer(line):
                _remember(match.group(1))
            remaining = ANGLE_SEGMENT_RE.sub(' ', line)
            for token in SEPARATOR_RE.split(remaining):
                token = token.strip()
                if not token:
                    continue
                if '@' in token or EMAIL_RE.match(token.strip('<>').strip('"')):
                    _remember(token)
    return valid, invalid


def extract_emails(value):
    """仅返回有效邮箱地址（去重、保持首次大小写）。"""
    valid, _ = _parse_emails(value)
    return valid


def normalize_emails(value):
    """解析邮箱文本/数组，返回 (有效去重列表, 无效列表)。"""
    return _parse_emails(value)


def is_valid_email(email):
    return bool(EMAIL_RE.match(str(email or '').strip()))


def parse_contact_lines(text, default_factory=''):
    """解析通讯录文本，返回 (联系人列表, 无效行列表)。

    支持：
    - 张三 <zhangsan@x.com>
    - 张三 J6-1 <zhangsan@x.com>
    - 张三,J6-1,zhangsan@x.com
    """
    contacts = []
    invalid = []
    default_factory = str(default_factory or '').strip()
    text = str(text or '').replace('\r\n', '\n').replace('\r', '\n')
    for raw_line in text.split('\n'):
        line = raw_line.strip()
        if not line:
            continue
        email = ''
        prefix = ''
        angle = ANGLE_EMAIL_RE.search(line)
        if angle:
            candidate = angle.group(1).strip().strip('"').strip("'")
            if EMAIL_RE.match(candidate):
                email = candidate
                prefix = line[:angle.start()]
            else:
                invalid.append(line)
                continue
        else:
            token = EMAIL_TOKEN_RE.search(line)
            if token and EMAIL_RE.match(token.group(0).strip()):
                email = token.group(0).strip()
                prefix = line[:token.start()]
            if not email:
                invalid.append(line)
                continue

        tokens = [item.strip().strip('"').strip("'")
                  for item in SEPARATOR_RE.split(prefix) if item.strip()]
        if tokens:
            name = tokens[0]
            factory = ' '.join(tokens[1:]).strip() or default_factory
        else:
            name = email.split('@')[0]
            factory = default_factory
        matched = match_factory(factory) if factory else ''
        if matched:
            factory = matched
        contacts.append({
            'name': name,
            'email': email,
            'factory': factory,
            'department': '',
            'role': '收件人',
            'note': '由文本通讯录导入',
        })
    return contacts, invalid


def import_contacts(text, default_factory=''):
    """批量导入通讯录文本；已存在邮箱只补全空字段，不覆盖已有内容。"""
    contacts, invalid = parse_contact_lines(text, default_factory=default_factory)
    data = load()
    existing = {str(item.get('email') or '').lower(): item
                for item in data.get('address_book', [])}
    added = 0
    updated = 0
    skipped = 0
    for contact in contacts:
        key = contact['email'].lower()
        target = existing.get(key)
        if target is not None:
            changed = False
            for field in ('name', 'factory', 'department'):
                if contact.get(field) and not target.get(field):
                    target[field] = contact[field]
                    changed = True
            if changed:
                updated += 1
            else:
                skipped += 1
            continue
        target = {
            'id': _new_id('c'),
            'name': contact.get('name') or contact['email'].split('@')[0],
            'email': contact['email'],
            'department': contact.get('department') or '',
            'factory': contact.get('factory') or '',
            'role': contact.get('role') or '收件人',
            'note': contact.get('note') or '由文本通讯录导入',
        }
        data.setdefault('address_book', []).append(target)
        existing[key] = target
        added += 1
    data.setdefault('address_book', []).sort(
        key=lambda item: (item.get('factory', ''), item.get('name', ''), item.get('email', '')))
    try:
        save(data)
    except Exception as exc:
        return {'success': False, 'message': '导入失败（请检查 data 目录权限）：%s' % exc,
                'added': 0, 'updated': 0, 'skipped': 0, 'invalid': invalid}
    return {
        'success': True,
        'message': '已导入 %d 个联系人，补全 %d 个，跳过 %d 个' % (added, updated, skipped),
        'added': added,
        'updated': updated,
        'skipped': skipped,
        'invalid': invalid,
    }


def import_factory_contacts(factory_ref):
    """把指定厂区的收件人/抄送导入通讯录；同一邮箱以收件人角色优先。"""
    ref = str(factory_ref or '').strip()
    if not ref:
        return {'success': False, 'message': '请选择要导入的厂区',
                'added': 0, 'updated': 0, 'skipped': 0}
    matched = None
    for item in list_factories():
        if item.get('id') == ref or item.get('name', '').lower() == ref.lower():
            matched = item
            break
    if matched is None:
        return {'success': False, 'message': '厂区不存在：%s' % ref,
                'added': 0, 'updated': 0, 'skipped': 0}

    factory_name = matched.get('name', '')
    to_people, _ = parse_contact_lines('\n'.join(matched.get('recipients') or []),
                                       default_factory=factory_name)
    cc_people, _ = parse_contact_lines('\n'.join(matched.get('cc') or []),
                                       default_factory=factory_name)
    to_keys = {item['email'].lower() for item in to_people}
    contacts = [(item, '收件人') for item in to_people]
    contacts.extend((item, '抄送') for item in cc_people
                    if item['email'].lower() not in to_keys)

    data = load()
    existing = {str(item.get('email') or '').lower(): item
                for item in data.get('address_book', [])}
    added = 0
    updated = 0
    skipped = 0
    for contact, role in contacts:
        email = contact['email']
        key = email.lower()
        target = existing.get(key)
        if target is not None:
            changed = False
            for field in ('name', 'factory'):
                if contact.get(field) and not target.get(field):
                    target[field] = contact[field]
                    changed = True
            if not target.get('role'):
                target['role'] = role
                changed = True
            if changed:
                updated += 1
            else:
                skipped += 1
            continue
        target = {
            'id': _new_id('c'),
            'name': contact.get('name') or email.split('@')[0],
            'email': email,
            'department': '',
            'factory': contact.get('factory') or factory_name,
            'role': role,
            'note': '由厂区名单导入',
        }
        data.setdefault('address_book', []).append(target)
        existing[key] = target
        added += 1
    data.setdefault('address_book', []).sort(
        key=lambda item: (item.get('factory', ''), item.get('name', ''), item.get('email', '')))
    try:
        save(data)
    except Exception as exc:
        return {'success': False, 'message': '导入失败（请检查 data 目录权限）：%s' % exc,
                'added': 0, 'updated': 0, 'skipped': 0}
    return {
        'success': True,
        'message': '厂区「%s」已导入 %d 个联系人，补全 %d 个，跳过 %d 个'
                   % (matched.get('name', ''), added, updated, skipped),
        'added': added,
        'updated': updated,
        'skipped': skipped,
    }


def _new_id(prefix):
    return '%s_%s' % (prefix, uuid.uuid4().hex[:12])


def list_factories():
    return load().get('factories', [])


def reorder_factories(factory_ids):
    """按给定 id 顺序重排厂区卡片并持久化。

    未列出的厂区按原顺序追加到末尾；未知 id 忽略、重复 id 只保留一次。
    """
    ordered_ids = []
    seen = set()
    for raw in factory_ids or []:
        item_id = str(raw or '').strip()
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        ordered_ids.append(item_id)
    if not ordered_ids:
        return {'success': False, 'message': '排序列表不能为空'}
    data = load()
    factories = data.get('factories', [])
    by_id = {str(item.get('id') or ''): item for item in factories}
    ordered = []
    used = set()
    for item_id in ordered_ids:
        target = by_id.get(item_id)
        if target is None or item_id in used:
            continue
        used.add(item_id)
        ordered.append(target)
    if not ordered:
        return {'success': False, 'message': '厂区不存在，排序未保存'}
    for item in factories:
        if str(item.get('id') or '') not in used:
            ordered.append(item)
    data['factories'] = ordered
    try:
        save(data)
    except Exception as exc:
        return {'success': False,
                'message': '排序保存失败（请检查 data 目录权限）：%s' % exc}
    return {'success': True, 'message': '厂区顺序已保存', 'factories': ordered}


def list_people():
    return load().get('address_book', [])


def upsert_factory(payload):
    """新增/更新厂区名单。payload: {id?, name, recipients, cc, note}。"""
    payload = payload or {}
    name = str(payload.get('name') or '').strip()
    if not name:
        return {'success': False, 'message': '厂区名称不能为空'}
    recipients, invalid_to = normalize_entries(payload.get('recipients'))
    cc, invalid_cc = normalize_entries(payload.get('cc'))
    aliases = _normalize_aliases(payload.get('aliases'))
    nested_value = payload.get('nested_factories', payload.get('nested', ''))
    nested_rules = parse_nested_rules(name, nested_value)
    nested_factories = parse_nested_factories(name, nested_value)
    seen = {entry_email(item).lower() for item in recipients}
    cc = [item for item in cc if entry_email(item).lower() not in seen]
    if invalid_to or invalid_cc:
        return {'success': False,
                'message': '存在格式不正确的邮箱地址，请修正后保存',
                'invalid': {'recipients': invalid_to, 'cc': invalid_cc}}
    data = load()
    factory_id = str(payload.get('id') or '').strip()
    target = None
    for item in data['factories']:
        if factory_id and item.get('id') == factory_id:
            target = item
            break
        if item.get('name', '').lower() == name.lower() and item.get('id') != factory_id:
            return {'success': False, 'message': '厂区名称已存在：%s' % name}
    if target is None:
        if not factory_id:
            factory_id = _new_id('f')
        target = {'id': factory_id, 'name': name, 'aliases': [],
                  'nested_factories': [], 'nested_rules': [],
                  'recipients': [], 'cc': [], 'note': ''}
        data['factories'].append(target)
    target['name'] = name
    target['aliases'] = aliases
    target['nested_factories'] = nested_factories
    target['nested_rules'] = nested_rules
    target['recipients'] = recipients
    target['cc'] = cc
    target['note'] = str(payload.get('note') or '')
    try:
        save(data)
    except Exception as exc:
        return {'success': False, 'message': '厂区名单写入失败（请检查 data 目录权限）：%s' % exc}
    return {'success': True, 'message': '厂区名单已保存', 'factory': target}


def delete_factory(factory_id):
    data = load()
    before = len(data['factories'])
    data['factories'] = [item for item in data['factories'] if item.get('id') != factory_id]
    if len(data['factories']) == before:
        return {'success': False, 'message': '厂区不存在'}
    try:
        save(data)
    except Exception as exc:
        return {'success': False, 'message': '厂区删除失败（请检查 data 目录权限）：%s' % exc}
    return {'success': True, 'message': '厂区已删除'}


def upsert_person(payload):
    """新增/更新通讯录联系人。payload: {id?, name, email, department, factory, role, note}。"""
    payload = payload or {}
    name = str(payload.get('name') or '').strip()
    email = str(payload.get('email') or '').strip()
    valid, invalid = normalize_emails(email)
    if invalid or len(valid) != 1:
        return {'success': False, 'message': '请输入一个标准邮箱地址：%s' % email}
    email = valid[0]
    if not name:
        name = email.split('@')[0]
    person_id = str(payload.get('id') or '').strip()
    data = load()
    target = None
    for item in data['address_book']:
        if person_id and item.get('id') == person_id:
            target = item
            continue
        if item.get('email', '').lower() == email.lower() and item.get('id') != person_id:
            return {'success': False, 'message': '该邮箱已在通讯录中：%s' % email}
    if target is None:
        if not person_id:
            person_id = _new_id('c')
        target = {'id': person_id}
        data['address_book'].append(target)
    target.update({
        'name': name,
        'email': email,
        'department': str(payload.get('department') or '').strip(),
        'factory': str(payload.get('factory') or '').strip(),
        'role': str(payload.get('role') or '收件人').strip(),
        'note': str(payload.get('note') or '').strip(),
    })
    data['address_book'].sort(key=lambda item: (item.get('factory', ''), item.get('name', ''), item.get('email', '')))
    try:
        save(data)
    except Exception as exc:
        return {'success': False, 'message': '联系人写入失败（请检查 data 目录权限）：%s' % exc}
    return {'success': True, 'message': '联系人已保存', 'contact': target}


def delete_person(person_id):
    data = load()
    before = len(data['address_book'])
    data['address_book'] = [item for item in data['address_book'] if item.get('id') != person_id]
    if len(data['address_book']) == before:
        return {'success': False, 'message': '联系人不存在'}
    try:
        save(data)
    except Exception as exc:
        return {'success': False, 'message': '联系人删除失败（请检查 data 目录权限）：%s' % exc}
    return {'success': True, 'message': '联系人已删除'}


_TYPE_COMPANION_SUFFIX = {'ipqc': 'IPQC'}


def _type_companion_names(base_name, file_type):
    """返回类型专属名单的候选厂区名（已规范化）。

    IPQC 文件优先使用“原厂区名 + IPQC”的伴生厂区，例如 J6-1 → J6-1IPQC；
    厂区名带中文后缀时也接受纯编码伴生名，例如 J6-2研发线 → J6-2IPQC。
    """
    suffix = _TYPE_COMPANION_SUFFIX.get(str(file_type or '').strip().lower())
    base_key = _normalize_match_text(base_name)
    if not suffix or not base_key:
        return []
    names = [base_key + suffix, base_key + '-' + suffix,
             base_key + '_' + suffix]
    code_match = _CODE_RE.match(base_key)
    if code_match:
        code = code_match.group(0).rstrip('._-')
        if code and code != base_key:
            names.extend([code + suffix, code + '-' + suffix,
                          code + '_' + suffix])
    result = []
    seen = set()
    for name in names:
        if name and name not in seen:
            seen.add(name)
            result.append(name)
    return result


def _find_type_companion(factories, base_item, file_type):
    """查找非空的类型伴生名单；全部为空时返回 None 以便回退原厂区。"""
    fallback = None
    for target in _type_companion_names(base_item.get('name'), file_type):
        for item in factories:
            if item is base_item:
                continue
            if _normalize_match_text(item.get('name')) != target:
                continue
            if item.get('recipients') or item.get('cc'):
                return item
            if fallback is None:
                fallback = item
    return fallback if (fallback and (fallback.get('recipients') or fallback.get('cc'))) else None


def resolve_lists(factory_name, fallback_to=None, file_type=''):
    """按厂区名称解析收件人/抄送；找不到时回退到全局收件人。

    file_type 为 ``ipqc`` 时优先使用“厂区名+IPQC”伴生厂区的名单，
    没有配置则回退原厂区；大货/未识别类型始终使用原厂区名单。

    to/cc 为纯邮箱地址（发送用）；to_entries/cc_entries 保留“姓名 厂别 <邮箱>”
    形式（路径二填入完整信息用）。
    """
    factory_name = str(factory_name or '').strip()
    file_type = str(file_type or '').strip().lower()
    to_entries = []
    cc_entries = []
    matched = None
    recipient_factory = ''
    type_routed = False
    factories = list_factories()
    if factory_name:
        for item in factories:
            if item.get('name', '').lower() == factory_name.lower() or item.get('id') == factory_name:
                matched = item
                break
    if matched:
        list_item = _find_type_companion(factories, matched, file_type) or matched
        type_routed = list_item is not matched
        to_entries = list(list_item.get('recipients') or [])
        cc_entries = list(list_item.get('cc') or [])
        source = 'factory'
        name = matched.get('name', '')
        recipient_factory = list_item.get('name', '')
    else:
        to_entries = [str(a).strip() for a in (fallback_to or []) if str(a).strip()]
        cc_entries = []
        source = 'global' if to_entries else 'empty'
        name = ''
    to_addrs = [entry_email(item) for item in to_entries if entry_email(item)]
    cc_addrs = [entry_email(item) for item in cc_entries if entry_email(item)]
    # 同一地址不重复出现在抄送与收件人中
    seen = {item.lower() for item in to_addrs}
    cc_entries = [item for item in cc_entries
                  if entry_email(item).lower() not in seen]
    cc_addrs = [item for item in cc_addrs if item.lower() not in seen]
    return {'success': True, 'factory': name, 'source': source,
            'recipient_factory': recipient_factory,
            'type_routed': type_routed, 'file_type': file_type,
            'to': to_addrs, 'cc': cc_addrs,
            'to_entries': to_entries, 'cc_entries': cc_entries,
            'total': len(to_addrs) + len(cc_addrs)}


_CODE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*')
_SUFFIX_RE = re.compile(r'(?:厂区|工厂|研发线|生产线|车间|事业部|基地|分部|厂|线)$')


def _normalize_match_text(text):
    text = str(text or '').upper()
    if not text:
        return ''
    for source, target in (('　', ' '), ('－', '-'), ('—', '-'), ('–', '-'), ('＿', '_')):
        text = text.replace(source, target)
    return re.sub(r'\s+', '', text)


def _is_ascii_alnum(char):
    return bool(char) and char.isascii() and char.isalnum()


def _contains_with_boundary(text, candidate):
    """子串匹配；ASCII 编码两侧必须有非字母数字边界，避免 J6-1 命中 J6-10。"""
    if not candidate:
        return False
    start = 0
    length = len(candidate)
    while True:
        index = text.find(candidate, start)
        if index < 0:
            return False
        before = text[index - 1] if index > 0 else ''
        after = text[index + length] if index + length < len(text) else ''
        if not (_is_ascii_alnum(candidate[0]) and _is_ascii_alnum(before)) and \
                not (_is_ascii_alnum(candidate[-1]) and _is_ascii_alnum(after)):
            return True
        start = index + 1


_RULE_QUOTES = " \t\r\n'\"‘’“”`"
_RULE_SEGMENT_RE = re.compile(r'[;；\n|]+')
_RULE_VALUE_RE = re.compile(r'[,，;；、\n|]+')


def _clean_rule_piece(text):
    """去掉配置片段两侧的空白、引号与全角标点。"""
    return str(text or '').strip().strip(_RULE_QUOTES).strip()


def _normalize_nested_value(item, main_key):
    """把嵌套厂别值规范为 (显示名, 匹配键)；主厂别自身返回 (None, '')。"""
    item = _clean_rule_piece(item).strip('-－—').strip()
    if not item:
        return None, ''
    key = _normalize_match_text(item)
    if not key or key == main_key:
        return None, ''
    prefix = main_key + '-'
    if main_key and key.startswith(prefix):
        item = _clean_rule_piece(item[len(main_key) + 1:])
        key = _normalize_match_text(item)
        if not key or key == main_key:
            return None, ''
    if re.fullmatch(r'[A-Za-z0-9._-]+', item):
        item = item.upper()
        key = item
    return item, key


def _rule_for(rules, by_main, main_name, main_key):
    """按主厂别复用/创建规则，保持配置中的先后顺序。"""
    key = _normalize_match_text(main_name)
    if key in by_main:
        return by_main[key]
    rule = {'main': _clean_rule_piece(main_name) or str(main_name or '').strip(),
            'nested': []}
    rules.append(rule)
    if key:
        by_main[key] = rule
    return rule


def _append_nested(rule, value, main_key):
    item, key = _normalize_nested_value(value, main_key)
    if item is None:
        return
    for existing in rule['nested']:
        if _normalize_match_text(existing) == key:
            return
    rule['nested'].append(item)


def parse_nested_rules(main_name, value):
    """解析厂别匹配配置，返回 ``[{'main': 主要格式, 'nested': [...]}, ...]``。

    新格式为键值对：``'J6-6研发线':'J10-1';'J10-2'``（冒号可用全角，
    引号可省略）；同一主要格式下的多个嵌套格式用分号分隔。旧格式
    ``主要厂别-嵌套厂别1；嵌套厂别2`` 仍按传入的 ``main_name`` 解析。
    """
    main_key = _normalize_match_text(main_name)
    rules = []
    by_main = {}
    current = None

    def _add_mapping(main, nested_values):
        nonlocal current
        main = _clean_rule_piece(main) or str(main_name or '').strip()
        current = _rule_for(rules, by_main, main, _normalize_match_text(main))
        for nested in nested_values:
            _append_nested(current, nested, main_key)

    if isinstance(value, (list, tuple)):
        segments = []
        for item in value:
            if isinstance(item, dict):
                nested = item.get('nested')
                if isinstance(nested, str):
                    nested_values = _RULE_VALUE_RE.split(nested)
                elif isinstance(nested, (list, tuple, set)):
                    nested_values = list(nested)
                else:
                    nested_values = []
                _add_mapping(item.get('main') or main_name, nested_values)
            else:
                segments.extend(_RULE_SEGMENT_RE.split(str(item or '')))
    else:
        text = str(value or '').replace('\r\n', '\n').replace('\r', '\n')
        segments = _RULE_SEGMENT_RE.split(text)

    for segment in segments:
        piece = _clean_rule_piece(segment)
        if not piece:
            continue
        colon = piece.find(':')
        if colon < 0:
            colon = piece.find('：')
        if colon >= 0:
            main = _clean_rule_piece(piece[:colon]) or str(main_name or '').strip()
            values = _RULE_VALUE_RE.split(piece[colon + 1:])
            _add_mapping(main, values)
        elif current is not None:
            for nested in _RULE_VALUE_RE.split(piece):
                _append_nested(current, nested, main_key)
        else:
            main = str(main_name or '').strip()
            _add_mapping(main, _RULE_VALUE_RE.split(piece))
    return [rule for rule in rules if rule['nested']]


def parse_nested_factories(main_name, value):
    """解析厂别匹配配置，返回属于当前主厂别的嵌套厂别名。

    兼容键值对 ``'主要格式':'嵌套格式1';'嵌套格式2'`` 与旧格式
    ``主要厂别-嵌套厂别1；嵌套厂别2``；纯嵌套列表同样支持。
    """
    main_key = _normalize_match_text(main_name)
    if isinstance(value, (list, tuple)):
        has_mapping = any(isinstance(item, dict) for item in value)
    else:
        text = str(value or '')
        has_mapping = ':' in text or '：' in text
    if has_mapping:
        result = []
        seen = set()
        for rule in parse_nested_rules(main_name, value):
            if _normalize_match_text(rule.get('main')) != main_key:
                continue
            for item in rule.get('nested') or []:
                key = _normalize_match_text(item)
                if not key or key in seen:
                    continue
                seen.add(key)
                result.append(item)
        return result

    chunks = ([str(item) for item in value]
              if isinstance(value, (list, tuple))
              else ENTRY_SPLIT_RE.split(str(value or '')))
    result = []
    seen = set()
    for chunk in chunks:
        item, key = _normalize_nested_value(chunk, main_key)
        if item is None or key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _match_positions(text, candidate):
    """返回候选在文本中所有满足边界规则的位置。"""
    positions = []
    if not candidate:
        return positions
    start = 0
    length = len(candidate)
    while True:
        index = text.find(candidate, start)
        if index < 0:
            return positions
        before = text[index - 1] if index > 0 else ''
        after = text[index + length] if index + length < len(text) else ''
        if not (_is_ascii_alnum(candidate[0]) and _is_ascii_alnum(before)) and \
                not (_is_ascii_alnum(candidate[-1]) and _is_ascii_alnum(after)):
            positions.append(index)
        start = index + 1


def _candidate_positions(text, candidates):
    result = []
    for candidate, category in candidates:
        for position in _match_positions(text, candidate):
            result.append((position, len(candidate), category))
    return result


def _factory_match_candidates(factory):
    """返回 (候选文本, 类别分)：全名 4000 > 别名 3000 > 编码 2000 > 去后缀 1000。"""
    candidates = []
    name = _normalize_match_text(factory.get('name'))
    if name:
        candidates.append((name, 4000))
        code_match = _CODE_RE.match(name)
        if code_match:
            code = code_match.group(0).rstrip('._-')
            if code and code != name:
                candidates.append((code, 2000))
        stripped = _SUFFIX_RE.sub('', name)
        if stripped and stripped != name:
            candidates.append((stripped, 1000))
    for alias in _normalize_aliases(factory.get('aliases')):
        alias_key = _normalize_match_text(alias)
        if alias_key:
            candidates.append((alias_key, 3000))
    return candidates


def _factory_nested_rules(factory):
    """合并显式键值规则与旧的 nested_factories 字段。"""
    name = str(factory.get('name') or '').strip()
    rules = []
    seen = set()
    raw_rules = factory.get('nested_rules') or []
    if isinstance(raw_rules, (list, tuple)):
        for rule in raw_rules:
            if not isinstance(rule, dict):
                continue
            main = _clean_rule_piece(rule.get('main')) or name
            nested_raw = rule.get('nested')
            if isinstance(nested_raw, str):
                nested = _RULE_VALUE_RE.split(nested_raw)
            elif isinstance(nested_raw, (list, tuple, set)):
                nested = list(nested_raw)
            else:
                nested = []
            nested = [str(item) for item in nested if str(item).strip()]
            key = (_normalize_match_text(main),
                   tuple(_normalize_match_text(item) for item in nested))
            if not nested or key in seen:
                continue
            seen.add(key)
            rules.append({'main': main, 'nested': nested})
    legacy = factory.get('nested_factories') or []
    if legacy:
        key = (_normalize_match_text(name),
               tuple(_normalize_match_text(item) for item in legacy))
        if key not in seen:
            rules.append({'main': name, 'nested': list(legacy)})
    return rules


def _explicit_nested_match(normalized, factories, by_ref):
    """按显式规则匹配。

    主厂别出现且嵌套厂别位于其后时取末尾嵌套厂别；嵌套厂别在前时
    仍以显式配置的主厂别为准，避免被通用“最长名称”规则误判。
    """
    best = None
    for item in factories:
        for rule in _factory_nested_rules(item):
            main_item = by_ref.get(_normalize_match_text(rule.get('main')))
            if main_item is None:
                continue
            main_positions = _candidate_positions(
                normalized, _factory_match_candidates(main_item))
            if not main_positions:
                continue
            main_pos = max(position for position, _length, _category in main_positions)
            main_length = max(length for position, length, _category in main_positions
                              if position == main_pos)
            candidate = (main_pos, main_length,
                         str(main_item.get('name') or '').strip())
            nested_best = None
            for nested_name in rule.get('nested') or []:
                nested_item = by_ref.get(_normalize_match_text(nested_name))
                if nested_item is None:
                    continue
                for position, length, _category in _candidate_positions(
                        normalized, _factory_match_candidates(nested_item)):
                    if position <= main_pos:
                        continue
                    key = (position, length)
                    if nested_best is None or key > nested_best[0]:
                        nested_best = (key, str(nested_item.get('name') or '').strip())
            if nested_best is not None:
                candidate = (nested_best[0][0], nested_best[0][1], nested_best[1])
            if best is None or candidate[:2] > best[:2]:
                best = candidate
    return best[2] if best is not None else ''


def match_factory(text):
    """从文件名/文本中匹配已配置厂区；类别优先，其次候选长度。

    显式配置（键值对 ``'主要格式':'嵌套格式'`` 或旧格式）优先：文件名
    同时包含主要厂别与嵌套厂别时，取主要厂别之后末尾的嵌套厂别为实际
    生效厂别（如 J6-6..._J10-1）；嵌套厂别在主要厂别之前时不覆盖显式
    配置的主厂别。
    """
    normalized = _normalize_match_text(text)
    if not normalized:
        return ''
    factories = list_factories()
    by_ref = {}
    for item in factories:
        name_key = _normalize_match_text(item.get('name'))
        if name_key:
            by_ref.setdefault(name_key, item)
        for alias in _normalize_aliases(item.get('aliases')):
            alias_key = _normalize_match_text(alias)
            if alias_key:
                by_ref.setdefault(alias_key, item)
    explicit = _explicit_nested_match(normalized, factories, by_ref)
    if explicit:
        return explicit
    best_key = None
    best_name = ''
    for item in factories:
        name = str(item.get('name') or '').strip()
        if not name:
            continue
        for candidate, category in _factory_match_candidates(item):
            if not _contains_with_boundary(normalized, candidate):
                continue
            key = (category + min(len(candidate), 999), len(candidate))
            if best_key is None or key > best_key:
                best_key = key
                best_name = name
    return best_name


def import_global(to_addrs):
    """把全局收件人导入通讯录（已存在的跳过），便于后续按厂区分配。"""
    valid, invalid = normalize_emails(to_addrs)
    data = load()
    existing = {item.get('email', '').lower() for item in data['address_book']}
    added = 0
    for email in valid:
        if email.lower() in existing:
            continue
        data['address_book'].append({
            'id': _new_id('c'),
            'name': email.split('@')[0],
            'email': email,
            'department': '',
            'factory': '',
            'role': '收件人',
            'note': '由全局收件人导入',
        })
        existing.add(email.lower())
        added += 1
    data['address_book'].sort(key=lambda item: (item.get('factory', ''), item.get('name', ''), item.get('email', '')))
    try:
        save(data)
    except Exception as exc:
        return {'success': False, 'message': '导入失败（请检查 data 目录权限）：%s' % exc}
    return {'success': True, 'message': '已导入 %d 个联系人' % added,
            'added': added, 'invalid': invalid}


def export_address_lines():
    """按标准邮箱格式导出通讯录（每行一个地址，去重）。"""
    valid, _ = normalize_emails([item.get('email', '') for item in list_people()])
    return '\n'.join(valid)
