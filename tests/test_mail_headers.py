# -*- coding: utf-8 -*-
"""发件人格式与标准邮件头测试。

覆盖两个现场问题：
1. 发件人支持 ``显示名<邮箱地址>``，From 头规范化，SMTP envelope 只用纯地址；
2. 生成邮件必须带 RFC 5322 标准的 Date/Message-ID，避免收件方延迟或判为可疑。
"""
import tempfile
import unittest
from email import message_from_string, policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from unittest import mock

import mailer
import path1_eml


class _FakeSMTP:
    last_message = ''
    last_from = None
    last_recipients = None

    def __init__(self, *args, **kwargs):
        pass

    def login(self, user, password):
        return None

    def sendmail(self, from_addr, recipients, message):
        _FakeSMTP.last_message = message
        _FakeSMTP.last_from = from_addr
        _FakeSMTP.last_recipients = recipients
        return {}

    def quit(self):
        return None


def _cfg(from_addr):
    return {
        'smtp_server': 'smtp.test.com', 'smtp_port': 465, 'smtp_ssl': True,
        'smtp_starttls': False, 'smtp_user': '', 'smtp_password': '',
        'from_addr': from_addr, 'smtp_timeout': 5, 'smtp_local_hostname': '',
    }


class RawMessageCaptureTests(unittest.TestCase):
    def test_capture_raw_returns_serialized_message(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(
                _cfg('a@test.com'), ['b@test.com'], '同步测试', '正文',
                capture_raw=True)
        self.assertTrue(result['success'])
        self.assertIn(b'Subject:', result['raw_message'])
        self.assertIn(b'b@test.com', result['raw_message'])

    def test_raw_message_is_not_returned_by_default(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(
                _cfg('a@test.com'), ['b@test.com'], '主题', '正文')
        self.assertNotIn('raw_message', result)


class SenderFormatTests(unittest.TestCase):
    def test_display_name_sender_uses_bare_address_for_envelope_and_header(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(
                _cfg('mercerz8<user@example.com>'), ['a@test.com'],
                '主题', '正文')
        self.assertTrue(result['success'], result.get('message'))
        self.assertEqual(_FakeSMTP.last_from, 'user@example.com')
        msg = message_from_string(_FakeSMTP.last_message)
        self.assertEqual(parseaddr(msg['From']),
                         ('mercerz8', 'user@example.com'))

    def test_plain_sender_kept_as_is(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(
                _cfg('sender@test.com'), ['a@test.com'], '主题', '正文')
        self.assertTrue(result['success'], result.get('message'))
        self.assertEqual(_FakeSMTP.last_from, 'sender@test.com')
        msg = message_from_string(_FakeSMTP.last_message)
        self.assertEqual(parseaddr(msg['From'])[1], 'sender@test.com')

    def test_invalid_sender_is_config_error(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(
                _cfg('mercerz8'), ['a@test.com'], '主题', '正文')
        self.assertFalse(result['success'])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['failed_recipients'][0]['category'], 'config')
        self.assertIn('发件人地址', result['message'])


class RecipientHeaderTests(unittest.TestCase):
    def test_full_entries_are_used_in_to_and_cc_headers(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(
                _cfg('sender@test.com'), ['a@test.com'], '主题', '正文',
                cc_addrs=['cc@test.com'],
                to_entries=['张三 J6-1 <a@test.com>'],
                cc_entries=['李四 J6-2 <cc@test.com>'])
        self.assertTrue(result['success'], result.get('message'))
        msg = message_from_string(_FakeSMTP.last_message, policy=policy.default)
        self.assertEqual(parseaddr(msg['To']), ('张三 J6-1', 'a@test.com'))
        self.assertEqual(parseaddr(msg['Cc']), ('李四 J6-2', 'cc@test.com'))
        self.assertEqual(_FakeSMTP.last_recipients, ['a@test.com', 'cc@test.com'])

    def test_headers_fall_back_to_plain_addresses_without_entries(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(
                _cfg('sender@test.com'), ['a@test.com'], '主题', '正文')
        self.assertTrue(result['success'], result.get('message'))
        msg = message_from_string(_FakeSMTP.last_message, policy=policy.default)
        self.assertEqual(msg['To'], 'a@test.com')


class StandardHeaderTests(unittest.TestCase):
    def test_message_has_date_and_message_id(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(
                _cfg('mercerz8<user@example.com>'), ['a@test.com'],
                '主题', '正文')
        self.assertTrue(result['success'], result.get('message'))
        msg = message_from_string(_FakeSMTP.last_message)
        self.assertIsNotNone(parsedate_to_datetime(msg['Date']))
        self.assertRegex(msg['Message-ID'],
                         r'^<[^<>@\s]+@example\.com>$')

    def test_eml_full_entries_use_display_names_in_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = path1_eml.build_eml(
                '主题', '正文', [], tmp, 'sender@test.com', ['a@test.com'],
                cc_addrs=['cc@test.com'],
                to_entries=['张三 J6-1 <a@test.com>'],
                cc_entries=['李四 J6-2 <cc@test.com>'])
            self.assertTrue(result['success'], result.get('message'))
            with open(result['path'], 'rb') as handle:
                msg = BytesParser(policy=policy.default).parse(handle)
        self.assertEqual(parseaddr(msg['To']), ('张三 J6-1', 'a@test.com'))
        self.assertEqual(parseaddr(msg['Cc']), ('李四 J6-2', 'cc@test.com'))

    def test_eml_display_name_sender_has_valid_message_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = path1_eml.build_eml(
                '主题', '正文', [], tmp,
                'mercerz8<user@example.com>', ['a@test.com'])
            self.assertTrue(result['success'], result.get('message'))
            with open(result['path'], 'rb') as handle:
                msg = BytesParser(policy=policy.default).parse(handle)
        self.assertEqual(parseaddr(msg['From']),
                         ('mercerz8', 'user@example.com'))
        self.assertRegex(msg['Message-ID'],
                         r'^<[^<>@\s]+@example\.com>$')


if __name__ == '__main__':
    unittest.main()
