# -*- coding: utf-8 -*-
"""发送后 IMAP 退信（DSN）检查。"""
import time
import unittest
from unittest import mock

import bounce_check


DSN_NO_MX = '''From: postmaster@qq.com
To: sender@test.com
Subject: =?utf-8?b?6YKu5Lu26YCA5L+h?=
MIME-Version: 1.0
Content-Type: multipart/report; report-type=delivery-status;
 boundary="ABC"

--ABC
Content-Type: text/plain; charset=utf-8

您的邮件无法送达。
--ABC
Content-Type: message/delivery-status

Reporting-MTA: dns; qq.com
Arrival-Date: Fri, 12 Dec 2026 19:30:00 +0800

Final-Recipient: rfc822; invalid@example.invalid
Action: failed
Status: 5.1.2
Diagnostic-Code: smtp; 550 No MX Record Found

--ABC--
'''.encode('utf-8')


def _settings(**overrides):
    data = {
        'host': 'imap.qq.com', 'port': 993, 'ssl': True,
        'user': 'sender@test.com', 'password': 'secret',
        'folder': 'INBOX', 'timeout': 5.0,
    }
    data.update(overrides)
    return data


class FakeIMAP(object):
    def __init__(self, messages, internaldate=None):
        self.messages = list(messages)
        self.internaldate = internaldate or time.strftime(
            '%d-%b-%Y %H:%M:%S +0800', time.localtime())
        self.selected = ''
        self.logged_in = False
        self.logged_out = False

    def login(self, user, password):
        self.logged_in = True
        return 'OK', [b'logged in']

    def select(self, folder, readonly=False):
        self.selected = folder
        return 'OK', [str(len(self.messages)).encode()]

    def search(self, charset, *criteria):
        ids = ' '.join(str(i + 1) for i in range(len(self.messages)))
        return 'OK', [ids.encode()]

    def fetch(self, num, query):
        raw = self.messages[int(num) - 1]
        prefix = ('1 (INTERNALDATE "%s" BODY[] {%d}'
                  % (self.internaldate, len(raw))).encode()
        return 'OK', [(prefix, raw), b')']

    def logout(self):
        self.logged_out = True


class ParseBounceTests(unittest.TestCase):
    def test_parses_no_mx_dsn_with_recipient_and_reason(self):
        failures = bounce_check.parse_bounce(
            DSN_NO_MX, ['invalid@example.invalid', 'ok@test.com'])
        self.assertEqual(len(failures), 1)
        item = failures[0]
        self.assertEqual(item['email'], 'invalid@example.invalid')
        self.assertEqual(item['category'], 'unknown_domain')
        self.assertIn('域名不存在', item['message_cn'])
        self.assertEqual(item['code'], 550)

    def test_ignores_dsn_for_other_recipients(self):
        self.assertEqual(
            bounce_check.parse_bounce(DSN_NO_MX, ['ok@test.com']), [])

    def test_ignores_non_bounce_mail(self):
        raw = b'Subject: hello\r\n\r\nnormal mail'
        self.assertEqual(bounce_check.parse_bounce(raw, ['a@test.com']), [])

    def test_parses_plain_text_bounce_without_dsn_part(self):
        raw = (
            'Subject: =?utf-8?b?6YCA5L+h6YCa55+l?=\n'
            'Content-Type: text/plain; charset=utf-8\n'
            'Content-Transfer-Encoding: 8bit\n\n'
            '您的邮件无法送达。\n'
            '收件人（invalid@example.invalid）所属域名不存在，邮件无法送达。\n'
            'No MX Record Found\n'
        ).encode('utf-8')
        failures = bounce_check.parse_bounce(raw, ['invalid@example.invalid'])
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]['category'], 'unknown_domain')
        self.assertEqual(failures[0]['code'], 550)

    def test_plain_text_ignores_address_not_in_recipients(self):
        raw = (
            'Subject: 退信通知\n'
            'Content-Type: text/plain; charset=utf-8\n\n'
            '收件人（other@ab93.com）所属域名不存在，邮件无法送达。No MX Record Found\n'
        ).encode('utf-8')
        self.assertEqual(bounce_check.parse_bounce(raw, ['ok@test.com']), [])


class CheckBouncesTests(unittest.TestCase):
    def _config(self):
        return {
            'smtp_server': 'smtp.qq.com', 'smtp_user': 'sender@test.com',
            'smtp_password': 'secret', 'bounce_imap_folder': 'INBOX',
            'bounce_check_timeout': 0, 'bounce_check_interval': 0,
        }

    def test_detects_bounce_in_inbox(self):
        conn = FakeIMAP([DSN_NO_MX])
        result = bounce_check.check_bounces(
            self._config(), ['invalid@example.invalid'],
            since_ts=time.time() - 30,
            connection_factory=lambda *a, **k: conn)
        self.assertTrue(result['attempted'])
        self.assertEqual(len(result['failures']), 1)
        self.assertEqual(result['failures'][0]['email'], 'invalid@example.invalid')
        self.assertTrue(conn.logged_out)
        self.assertEqual(conn.selected, 'INBOX')

    def test_skips_without_imap_credentials(self):
        factory = mock.Mock()
        result = bounce_check.check_bounces(
            {'smtp_server': '', 'smtp_user': '', 'smtp_password': ''},
            ['a@test.com'], connection_factory=factory)
        self.assertTrue(result['skipped'])
        factory.assert_not_called()

    def test_ignores_messages_older_than_check_window(self):
        conn = FakeIMAP([DSN_NO_MX], internaldate='01-Jan-2020 00:00:00 +0800')
        result = bounce_check.check_bounces(
            self._config(), ['invalid@example.invalid'],
            since_ts=time.time() - 30,
            connection_factory=lambda *a, **k: conn)
        self.assertEqual(result['failures'], [])

    def test_returns_no_failures_when_inbox_clean(self):
        conn = FakeIMAP([b'Subject: hello\r\n\r\nnormal'])
        result = bounce_check.check_bounces(
            self._config(), ['a@test.com'],
            since_ts=time.time() - 30,
            connection_factory=lambda *a, **k: conn)
        self.assertTrue(result['attempted'])
        self.assertEqual(result['failures'], [])


class MonitorBouncesTests(unittest.TestCase):
    def _config(self):
        return {
            'smtp_server': 'smtp.qq.com', 'smtp_user': 'sender@test.com',
            'smtp_password': 'secret', 'bounce_imap_folder': 'INBOX',
        }

    def test_monitor_calls_callback_with_failures(self):
        conn = FakeIMAP([DSN_NO_MX])
        callbacks = []
        result = bounce_check.monitor_bounces(
            self._config(), ['invalid@example.invalid'],
            since_ts=time.time() - 30, timeout=0, interval=0,
            connection_factory=lambda *a, **k: conn,
            on_failures=callbacks.append)
        self.assertTrue(result['attempted'])
        self.assertEqual(len(result['failures']), 1)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(callbacks[0][0]['email'], 'invalid@example.invalid')

    def test_monitor_skips_without_credentials(self):
        factory = mock.Mock()
        result = bounce_check.monitor_bounces(
            {}, ['a@test.com'], connection_factory=factory)
        self.assertTrue(result['skipped'])
        factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
