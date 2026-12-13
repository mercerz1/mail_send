# -*- coding: utf-8 -*-
"""SMTP 邮件发送核心（smtplib + MIME）。独立于 Flask 应用，便于单元测试。

配置读取统一入口：smtp_config(config)
- 主 SMTP：config.json 顶层 smtp_server / smtp_port / smtp_ssl / smtp_starttls /
  smtp_user / smtp_password / from_addr / smtp_timeout / smtp_local_hostname
- 主路径失败时由 app.send_with_fallback 调用路径二（Foxmail GUI）兜底
"""
import mimetypes
import os
import smtplib
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from email.header import Header
from email.utils import (format_datetime, formataddr, getaddresses, make_msgid,
                         parseaddr)

EXCEL_MIME = {
    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    '.xls': 'application/vnd.ms-excel',
}

PLACEHOLDER_SMTP_SERVERS = {'smtp.example.com', 'example.com'}


def parse_sender(from_addr):
    """解析发件人配置，返回 (显示名, 纯邮箱地址)；无效时返回 ('', '')。

    支持 ``邮箱地址`` 和 ``显示名<邮箱地址>`` 两种写法；SMTP envelope
    与 Message-ID 只能使用纯地址。
    """
    text = str(from_addr or '').strip()
    if not text:
        return '', ''
    pairs = getaddresses([text])
    if len(pairs) != 1:
        return '', ''
    name, addr = pairs[0]
    addr = addr.strip()
    if not addr or '@' not in addr or any(ch in addr for ch in ' <>\r\n\t'):
        return '', ''
    return name.strip(), addr


def friendly_error(exc):
    """把常见 SMTP 异常翻译为可操作的中文提示，同时保留原始错误。"""
    text = str(exc)
    low = text.lower()
    if 'getaddrinfo failed' in low or 'name or service not known' in low:
        return ('无法解析 SMTP 服务器地址，请检查服务器域名与网络连接（%s）' % text)
    if 'wrong_version_number' in low or 'wrong version number' in low:
        return ('TLS/端口不匹配：465 通常勾选 SSL，587 通常勾选 STARTTLS，'
                '25 一般为明文，请调整加密方式（%s）' % text)
    if 'connection refused' in low:
        return '服务器拒绝连接，请检查端口、防火墙或服务器是否开放（%s）' % text
    if 'timed out' in low or 'timeout' in low:
        return '连接超时，请检查网络、端口与防火墙（%s）' % text
    if 'authentication' in low or '535' in low or '530' in low or '553' in low:
        return '服务器要求认证，请填写 SMTP 用户名/密码或改用路径一/二（%s）' % text
    if 'connection unexpectedly closed' in low or 'connection reset' in low:
        return ('服务器在连接/认证阶段主动断开，常见原因是账号或密码/授权码错误、'
                '账号被填成服务器地址，或服务器限制了当前 IP（%s）' % text)
    return text


def classify_recipient_failure(code, reason=''):
    """把收件人级别的 SMTP 拒绝码/原因标准化为中文分类。"""
    try:
        code_value = int(code or 0)
    except Exception:
        code_value = 0
    text = str(reason or '')
    low = text.lower()
    if ('no mx record' in low or 'mx record' in low or '5.1.2' in low
            or '域名不存在' in text or 'domain not found' in low):
        category = 'unknown_domain'
        message = '收件人邮箱所属域名不存在（无 MX 记录），邮件无法送达（SMTP %s）' % code_value
    elif code_value in (452, 552) or any(
            key in low for key in ('mailbox full', 'quota', 'over quota', '邮箱已满', '空间不足')):
        category = 'mailbox_full'
        message = '收件人邮箱已满或空间不足，无法接收邮件（SMTP %s）' % code_value
    elif code_value == 553 or 'mail from must equal' in low or 'sender address rejected' in low:
        category = 'sender'
        message = '发件人地址与认证账号不一致，服务器拒绝发送（SMTP %s）' % code_value
    elif code_value == 550 and ('5.1.1' in low or 'user unknown' in low or 'unknown user' in low):
        category = 'unknown_user'
        message = '收件人邮箱不存在或已停用（SMTP %s）' % code_value
    elif code_value == 550 and ('5.7.1' in low or 'relay' in low or 'denied' in low):
        category = 'relay_denied'
        message = '服务器拒绝为该收件人中继邮件（SMTP %s）' % code_value
    elif code_value == 554 or 'spam' in low:
        category = 'spam'
        message = '邮件被判定为垃圾邮件而拒绝（SMTP %s）' % code_value
    elif any(key in low for key in (
            'getaddrinfo failed', 'name or service not known', 'connection refused',
            'connection unexpectedly closed', 'connection reset', 'network is unreachable',
            'wrong version number', 'ssl')):
        category = 'connect'
        message = '无法连接 SMTP 服务器，请检查网络、端口与加密方式（%s）' % text
    elif code_value in (421, 450, 451) or any(
            key in low for key in ('temporar', 'try again', 'timeout', 'timed out')):
        category = 'temporary'
        message = '服务器临时故障或限流，请稍后重试（SMTP %s）' % code_value
    elif code_value in (530, 535) or 'authentication' in low or 'auth failed' in low:
        category = 'auth'
        message = 'SMTP 认证失败，请检查账号或密码/授权码（SMTP %s）' % code_value
    else:
        category = 'other'
        message = ('邮件发送失败（SMTP %s）%s' % (code_value, text)).strip()
    return {'category': category, 'message_cn': message,
            'code': code_value, 'reason': text}


def _failure_entry(email, code, reason):
    entry = {'email': str(email or '').strip()}
    entry.update(classify_recipient_failure(code, reason))
    return entry


def _refused_entries(refused):
    entries = []
    for email, detail in (refused or {}).items():
        if isinstance(detail, (tuple, list)) and detail:
            code = detail[0]
            reason = detail[1] if len(detail) > 1 else ''
        else:
            code = 0
            reason = detail
        if isinstance(reason, bytes):
            reason = reason.decode('utf-8', errors='replace')
        entries.append(_failure_entry(email, code, reason))
    return entries


def _with_status(result, status, delivered_count, failures):
    result['status'] = status
    result['delivered_count'] = max(0, int(delivered_count))
    result['failed_recipients'] = list(failures or [])
    return result


def _config_failed(message, recipients, to_addrs, cc_addrs):
    failures = []
    for email in recipients:
        entry = _failure_entry(email, 0, '')
        entry['category'] = 'config'
        entry['message_cn'] = message
        failures.append(entry)
    return _with_status(
        {'success': False, 'message': message, 'recipients': list(recipients),
         'to_recipients': list(to_addrs), 'cc_recipients': list(cc_addrs)},
        'failed', 0, failures)


def smtp_credential_error(smtp_cfg):
    """检查 SMTP 账号/密码的明显错误，返回可读提示；无问题返回空字符串。

    这类错误在连接阶段常表现为 Connection unexpectedly closed，
    提前拦截可以避免用户看到难以理解的 socket 报错。
    """
    server = str((smtp_cfg or {}).get('smtp_server') or '').strip()
    user = str((smtp_cfg or {}).get('smtp_user') or '').strip()
    password = str((smtp_cfg or {}).get('smtp_password') or '')
    if not user:
        return ''
    if server and user.lower() == server.lower():
        return ('SMTP 账号填成了服务器地址（%s）。请填写完整邮箱账号或服务器要求的用户名，'
                '密码/授权码单独填写' % user)
    if not password:
        return ('SMTP 账号已填写（%s），但密码/授权码为空。请补齐密码/授权码；'
                '若该服务器允许免密发信，请清空“SMTP 账号”' % user)
    return ''


def smtp_config(config):
    """把 config.json 中的 SMTP 配置归一化为 send_mail 所需结构。"""
    config = config or {}
    ssl_on = bool(config.get('smtp_ssl', True))
    try:
        port = int(config.get('smtp_port') or (465 if ssl_on else 25))
    except Exception:
        port = 465 if ssl_on else 25
    try:
        timeout = float(config.get('smtp_timeout') or 30)
    except Exception:
        timeout = 30.0
    return {
        'smtp_server': str(config.get('smtp_server') or '').strip(),
        'smtp_port': port,
        'smtp_ssl': ssl_on,
        'smtp_starttls': bool(config.get('smtp_starttls', False)) and not ssl_on,
        'smtp_user': str(config.get('smtp_user') or '').strip(),
        'smtp_password': str(config.get('smtp_password') or ''),
        'from_addr': str(config.get('from_addr') or '').strip(),
        'smtp_timeout': timeout,
        'smtp_local_hostname': str(config.get('smtp_local_hostname') or '').strip() or None,
    }


def test_login(smtp_cfg):
    """只建立连接并尝试认证（不发送邮件），用于验证账号/密码是否正确。

    返回 {'success', 'message', 'authenticated', 'auth_mechanisms', 'error_type'}；
    密码不会出现在任何返回值或错误文本中。
    """
    server_name = str((smtp_cfg or {}).get('smtp_server') or '').strip()
    user = str((smtp_cfg or {}).get('smtp_user') or '').strip()
    if not server_name:
        return {'success': False, 'error_type': 'config',
                'message': 'SMTP 服务器未配置，请先填写服务器地址'}
    if server_name.lower() in PLACEHOLDER_SMTP_SERVERS:
        return {'success': False, 'error_type': 'config',
                'message': 'SMTP 服务器仍为占位地址（%s），请填写真实服务器' % server_name}
    credential_error = smtp_credential_error(smtp_cfg)
    if credential_error:
        return {'success': False, 'error_type': 'config',
                'message': credential_error, 'authenticated': False}
    server = None
    try:
        timeout = float(smtp_cfg.get('smtp_timeout') or 30)
        local_hostname = str(smtp_cfg.get('smtp_local_hostname') or '').strip() or None
        port = int(smtp_cfg.get('smtp_port', 465))
        if smtp_cfg.get('smtp_ssl', True):
            server = smtplib.SMTP_SSL(server_name, port,
                                      timeout=timeout, local_hostname=local_hostname)
        else:
            server = smtplib.SMTP(server_name, port,
                                  timeout=timeout, local_hostname=local_hostname)
            if smtp_cfg.get('smtp_starttls'):
                server.ehlo()
                server.starttls()
                server.ehlo()
        try:
            server.ehlo()
        except Exception:
            pass
        try:
            mechanisms = str(server.esmtp_features.get('auth') or '').strip()
        except Exception:
            mechanisms = ''
        authenticated = False
        if user:
            server.login(user, smtp_cfg.get('smtp_password', ''))
            authenticated = True
        try:
            server.noop()
        except Exception:
            pass
        if authenticated:
            message = 'SMTP 登录成功（账号 %s 已通过认证）' % user
        else:
            message = 'SMTP 连接成功（未填写账号，按免密/中继模式）'
        if mechanisms:
            message += '；服务器支持的认证方式：%s' % mechanisms
        return {'success': True, 'message': message,
                'authenticated': authenticated,
                'auth_mechanisms': mechanisms,
                'server': server_name, 'port': port}
    except smtplib.SMTPAuthenticationError as exc:
        return {'success': False, 'error_type': 'auth', 'authenticated': False,
                'message': 'SMTP 认证失败：账号或密码/授权码不正确（%s）'
                           % friendly_error(exc)}
    except Exception as exc:
        return {'success': False, 'error_type': 'connect', 'authenticated': False,
                'message': 'SMTP 连接/认证失败：%s' % friendly_error(exc)}
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                try:
                    server.close()
                except Exception:
                    pass


def address_header(addrs, entries):
    """生成 To/Cc 头：有完整条目时带上“姓名 厂别”，否则只写地址。"""
    names = {}
    for entry in entries or []:
        name, addr = parseaddr(str(entry))
        if addr and name:
            names.setdefault(addr.lower(), name)
    parts = []
    for addr in addrs:
        name = names.get(addr.lower())
        parts.append(formataddr((name, addr)) if name else addr)
    return ', '.join(parts)


def _attach_raw(result, raw_message):
    """只在显式 capture_raw 时附带邮件原文，供 IMAP 已发送同步使用。"""
    if raw_message:
        result['raw_message'] = raw_message
    return result


def send_mail(smtp_cfg, to_addrs, subject, body, attachment_paths=None,
              cc_addrs=None, body_html=None, to_entries=None, cc_entries=None,
              capture_raw=False):
    """发送邮件（主题/正文 UTF-8、附件可多个，中文文件名安全）。

    to_entries/cc_entries 为“姓名 厂别 <邮箱>”完整条目，仅用于 To/Cc 头；
    SMTP envelope 始终使用纯邮箱地址。不传条目时头部也只写地址。

    返回 {'success', 'status', 'delivered_count', 'failed_recipients',
    'message', 'recipients', 'to_recipients', 'cc_recipients'}；
    status 为 success/partial/failed；任何异常不抛出，转为错误信息。
    """
    attachment_paths = [p for p in (attachment_paths or []) if p]
    to_addrs = [str(a).strip() for a in (to_addrs or []) if str(a).strip()]
    cc_addrs = [str(a).strip() for a in (cc_addrs or []) if str(a).strip()]
    # 收件人与抄送去重，且抄送不重复收件人
    seen = {item.lower() for item in to_addrs}
    cc_addrs = [item for item in cc_addrs if item.lower() not in seen]
    recipients = to_addrs + cc_addrs
    if not recipients:
        return _with_status(
            {'success': False, 'message': '收件人/抄送列表为空，请先配置名单',
             'recipients': [], 'to_recipients': to_addrs, 'cc_recipients': cc_addrs},
            'failed', 0, [])
    display_name, from_addr = parse_sender(smtp_cfg.get('from_addr'))
    if not from_addr:
        return _config_failed(
            '发件人地址未配置或格式无效（应填写 邮箱地址 或 显示名<邮箱地址>）',
            recipients, to_addrs, cc_addrs)
    server_name = str(smtp_cfg.get('smtp_server') or '').strip()
    if not server_name:
        return _config_failed('SMTP 服务器未配置', recipients, to_addrs, cc_addrs)
    if server_name.lower() in PLACEHOLDER_SMTP_SERVERS:
        return _config_failed(
            'SMTP 服务器仍为占位地址（%s），请在“邮件配置”中填写真实服务器' % server_name,
            recipients, to_addrs, cc_addrs)
    credential_error = smtp_credential_error(smtp_cfg)
    if credential_error:
        return _config_failed(credential_error, recipients, to_addrs, cc_addrs)

    msg = MIMEMultipart('mixed')
    msg['From'] = formataddr((display_name, from_addr)) if display_name else from_addr
    if to_addrs:
        msg['To'] = address_header(to_addrs, to_entries)
    if cc_addrs:
        msg['Cc'] = address_header(cc_addrs, cc_entries)
    msg['Subject'] = Header(subject or '(无主题)', 'utf-8')
    # RFC 5322 要求的 Date 与推荐的 Message-ID：标准邮件客户端都会生成，
    # 缺失时部分收件方（如 Outlook）会延迟收取或提高垃圾邮件评分。
    msg['Date'] = format_datetime(datetime.now().astimezone())
    domain = from_addr.rsplit('@', 1)[-1]
    try:
        domain.encode('ascii')
    except UnicodeEncodeError:
        domain = None
    msg['Message-ID'] = make_msgid(domain=domain)
    alternative = MIMEMultipart('alternative')
    alternative.attach(MIMEText(body or '', 'plain', 'utf-8'))
    if body_html:
        alternative.attach(MIMEText(body_html, 'html', 'utf-8'))
    msg.attach(alternative)
    for path in attachment_paths:
        with open(path, 'rb') as handle:
            content = handle.read()
        mime = EXCEL_MIME.get(os.path.splitext(path)[1].lower()) \
            or mimetypes.guess_type(path)[0] or 'application/octet-stream'
        maintype, _, subtype = mime.partition('/')
        part = MIMEApplication(content, _subtype=subtype or 'octet-stream')
        part.replace_header('Content-Type', mime)
        part.add_header('Content-Disposition', 'attachment',
                        filename=('utf-8', '', os.path.basename(path)))
        msg.attach(part)

    raw_message = None
    if capture_raw:
        try:
            raw_message = msg.as_bytes()
        except Exception:
            raw_message = None

    server = None
    try:
        timeout = float(smtp_cfg.get('smtp_timeout') or 30)
        local_hostname = str(smtp_cfg.get('smtp_local_hostname') or '').strip() or None
        port = int(smtp_cfg.get('smtp_port', 465))
        if smtp_cfg.get('smtp_ssl', True):
            server = smtplib.SMTP_SSL(smtp_cfg['smtp_server'], port,
                                      timeout=timeout, local_hostname=local_hostname)
        else:
            server = smtplib.SMTP(smtp_cfg['smtp_server'], port,
                                  timeout=timeout, local_hostname=local_hostname)
            if smtp_cfg.get('smtp_starttls'):
                server.ehlo()
                server.starttls()
                server.ehlo()
        if smtp_cfg.get('smtp_user'):
            server.login(smtp_cfg['smtp_user'], smtp_cfg.get('smtp_password', ''))
        refused = server.sendmail(from_addr, recipients, msg.as_string())
        failures = _refused_entries(refused)
        if failures:
            failed_lower = {item['email'].lower() for item in failures}
            delivered = [addr for addr in recipients if addr.lower() not in failed_lower]
            if delivered:
                message = ('邮件已发送给 %d 位收件人，%d 位失败（%s）'
                           % (len(delivered), len(failures), failures[0]['message_cn']))
                return _attach_raw(_with_status(
                    {'success': True, 'message': message, 'recipients': recipients,
                     'to_recipients': to_addrs, 'cc_recipients': cc_addrs},
                    'partial', len(delivered), failures), raw_message)
            return _with_status(
                {'success': False, 'message': '邮件发送失败：%s' % failures[0]['message_cn'],
                 'recipients': recipients,
                 'to_recipients': to_addrs, 'cc_recipients': cc_addrs},
                'failed', 0, failures)
        cc_text = '，抄送 %d 位' % len(cc_addrs) if cc_addrs else ''
        return _attach_raw(_with_status(
            {'success': True,
             'message': '邮件已发送给 %d 位收件人%s' % (len(to_addrs), cc_text),
             'recipients': recipients,
             'to_recipients': to_addrs,
             'cc_recipients': cc_addrs},
            'success', len(recipients), []), raw_message)
    except smtplib.SMTPRecipientsRefused as e:
        failures = _refused_entries(getattr(e, 'recipients', {}))
        if not failures:
            failures = [_failure_entry(addr, 0, str(e)) for addr in recipients]
        failed_lower = {item['email'].lower() for item in failures}
        delivered = [addr for addr in recipients if addr.lower() not in failed_lower]
        if delivered:
            message = ('邮件已发送给 %d 位收件人，%d 位失败（%s）'
                       % (len(delivered), len(failures), failures[0]['message_cn']))
            return _attach_raw(_with_status(
                {'success': True, 'message': message, 'recipients': recipients,
                 'to_recipients': to_addrs, 'cc_recipients': cc_addrs},
                'partial', len(delivered), failures), raw_message)
        return _with_status(
            {'success': False,
             'message': '邮件发送失败：%s' % (failures[0]['message_cn'] if failures else str(e)),
             'recipients': recipients, 'to_recipients': to_addrs, 'cc_recipients': cc_addrs},
            'failed', 0, failures)
    except Exception as e:
        message = '发送失败：%s' % friendly_error(e)
        failures = []
        for addr in recipients:
            entry = _failure_entry(addr, 0, str(e))
            entry['message_cn'] = message
            failures.append(entry)
        return _with_status(
            {'success': False, 'message': message, 'recipients': recipients,
             'to_recipients': to_addrs, 'cc_recipients': cc_addrs},
            'failed', 0, failures)
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass
