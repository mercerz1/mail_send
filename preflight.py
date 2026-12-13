# -*- coding: utf-8 -*-
"""主 SMTP 与两条备用路径的统一预检入口。"""
import smtplib
import socket

import mailer
import path1_eml
import path2_gui

PLACEHOLDER_SMTP_SERVERS = {'smtp.example.com', 'example.com'}


def _check(name, status, detail, hint=''):
    return {'name': name, 'status': status, 'detail': detail, 'hint': hint}


def smtp_precheck(config, connect=True):
    """主 SMTP 发送预检：参数、DNS、连接、加密协商与登录。"""
    cfg = mailer.smtp_config(config)
    checks = []
    server = cfg['smtp_server']
    placeholder = server.lower() in PLACEHOLDER_SMTP_SERVERS
    checks.append(_check(
        'SMTP 服务器', 'fail' if (not server or placeholder) else 'pass',
        ('占位地址：%s' % server) if placeholder else (server or '未配置'),
        '请填写真实的 SMTP 服务器地址（如 smtp.qq.com、mail.company.com）'
        if (not server or placeholder) else ''))

    user = cfg['smtp_user']
    credential_error = mailer.smtp_credential_error(cfg)
    if user and server and user.lower() == server.lower():
        checks.append(_check(
            'SMTP 账号', 'fail', '账号与服务器地址相同：%s' % user,
            '请填写完整邮箱账号或服务器用户名，不要把服务器地址填进账号'))
    else:
        checks.append(_check(
            'SMTP 账号', 'pass' if user else 'warn',
            user or '未填写（部分服务器允许免密/IP 认证）',
            '' if user else '若服务器要求认证，请填写用户名与密码/授权码'))
    if user and not cfg['smtp_password']:
        checks.append(_check(
            'SMTP 密码', 'fail', '账号已填写但密码/授权码为空',
            '请补齐密码/授权码；若服务器允许免密发信，请清空 SMTP 账号'))

    from_addr = cfg['from_addr']
    checks.append(_check(
        '发件人地址', 'pass' if from_addr else 'fail',
        from_addr or '未配置',
        '' if from_addr else '请在“邮件配置”中填写发件人地址'))

    to_addrs = [str(item).strip() for item in (config.get('to_addrs') or [])
                if str(item).strip()]
    checks.append(_check(
        '收件人', 'pass' if to_addrs else 'fail',
        '共 %d 个' % len(to_addrs),
        '' if to_addrs else '请配置全局收件人或选择厂区名单'))

    port = cfg['smtp_port']
    ssl_on = cfg['smtp_ssl']
    starttls = cfg['smtp_starttls']
    if ssl_on and starttls:
        checks.append(_check('加密方式', 'warn', 'SSL 与 STARTTLS 同时开启，将优先使用 SSL',
                             '通常二选一：465 用 SSL，587 用 STARTTLS'))
    elif ssl_on and port not in (465, 994):
        checks.append(_check('加密方式', 'warn',
                             '端口 %s 勾选了 SSL，请确认服务器确实使用 SSL' % port,
                             '465/994 通常使用 SSL；587 通常使用 STARTTLS；25 多为明文'))
    elif starttls and port == 465:
        checks.append(_check('加密方式', 'warn',
                             '端口 465 勾选了 STARTTLS，通常应为 SSL',
                             '请改为勾选 SSL，或确认端口是否正确'))
    elif not ssl_on and not starttls and port in (465, 587):
        checks.append(_check('加密方式', 'warn',
                             '端口 %s 未启用加密，而该端口通常需要加密' % port,
                             '465 请勾选 SSL；587 请勾选 STARTTLS'))
    else:
        mode = 'SSL' if ssl_on else ('STARTTLS' if starttls else '明文')
        checks.append(_check('加密方式', 'pass', '端口 %s，%s' % (port, mode)))

    if server and not placeholder and connect:
        try:
            infos = socket.getaddrinfo(server, port, type=socket.SOCK_STREAM)
            addresses = sorted({info[4][0] for info in infos})
            checks.append(_check('DNS 解析', 'pass',
                                 '%s → %s' % (server, ', '.join(addresses[:4]))))
        except Exception as exc:
            checks.append(_check('DNS 解析', 'fail',
                                 '%s 解析失败：%s' % (server, exc),
                                 '请检查服务器域名拼写、DNS 与网络连接'))
        else:
            session = None
            try:
                timeout = cfg['smtp_timeout']
                local_hostname = cfg['smtp_local_hostname']
                if ssl_on:
                    session = smtplib.SMTP_SSL(server, port, timeout=timeout,
                                               local_hostname=local_hostname)
                else:
                    session = smtplib.SMTP(server, port, timeout=timeout,
                                           local_hostname=local_hostname)
                    code, _ = session.ehlo()
                    if starttls:
                        if 'starttls' in (session.esmtp_features or {}):
                            session.starttls()
                            session.ehlo()
                            checks.append(_check('加密协商', 'pass', 'STARTTLS 升级成功'))
                        else:
                            checks.append(_check('加密协商', 'fail',
                                                 '服务器未声明 STARTTLS',
                                                 '请取消 STARTTLS，或确认端口是否正确'))
                    else:
                        checks.append(_check('加密协商', 'pass', '明文连接（未启用加密）'))
                if ssl_on:
                    checks.append(_check('加密协商', 'pass', 'SSL 连接建立成功'))
                if cfg['smtp_user'] and not credential_error:
                    try:
                        session.login(cfg['smtp_user'], cfg['smtp_password'])
                        checks.append(_check('SMTP 登录', 'pass', '登录成功'))
                    except Exception as exc:
                        checks.append(_check('SMTP 登录', 'fail',
                                             mailer.friendly_error(exc),
                                             '请检查账号/密码或授权码；部分邮箱需先开启 SMTP 服务'))
                checks.append(_check('SMTP 连接', 'pass', '连接成功：%s:%s' % (server, port)))
            except Exception as exc:
                checks.append(_check('SMTP 连接', 'fail',
                                     '%s:%s 失败：%s' % (server, port,
                                                        mailer.friendly_error(exc)),
                                     '请检查端口、加密方式与防火墙；465 用 SSL，587 用 STARTTLS'))
            finally:
                if session is not None:
                    try:
                        session.quit()
                    except Exception:
                        pass
    elif server and not placeholder and not connect:
        checks.append(_check('SMTP 连接', 'warn', '已跳过（connect=False）'))

    ok = not any(item['status'] == 'fail' for item in checks)
    return {'path': 'smtp', 'ok': ok, 'checks': checks,
            'detected': {'smtp': mailer.smtp_config(config)}}


def run(config, target='all', deep=False, force=False, connect=True):
    """执行指定路径（all/path1/path2/smtp）的前置校验并汇总。"""
    target = str(target or 'all').lower()
    results = {}
    if target in ('all', 'path1'):
        results['path1'] = path1_eml.precheck(config, deep=deep)
    if target in ('all', 'path2'):
        results['path2'] = path2_gui.precheck(config, force=force)
    if target in ('all', 'smtp'):
        results['smtp'] = smtp_precheck(config, connect=connect)

    checks = []
    for path_name, result in results.items():
        for item in result.get('checks') or []:
            checks.append(dict(item, path=path_name))
    summary = {
        'total': len(checks),
        'pass': len([c for c in checks if c['status'] == 'pass']),
        'warn': len([c for c in checks if c['status'] == 'warn']),
        'fail': len([c for c in checks if c['status'] == 'fail']),
    }
    return {'success': True, 'target': target, 'summary': summary,
            'results': results, 'checks': checks}
