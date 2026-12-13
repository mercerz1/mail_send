# -*- coding: utf-8 -*-
"""SMTP 失败分类、部分失败与 HTML 正文测试。"""
import email
import smtplib
import unittest
from unittest import mock

import mailer


def _smtp_cfg():
    return {
        'smtp_server': 'smtp.test.com',
        'smtp_port': 465,
        'smtp_ssl': True,
        'smtp_starttls': False,
        'smtp_user': '',
        'smtp_password': '',
        'from_addr': 'sender@test.com',
        'smtp_timeout': 5,
        'smtp_local_hostname': '',
    }


class FailureClassificationTests(unittest.TestCase):
    def test_mailbox_full(self):
        result = mailer.classify_recipient_failure(552, 'mailbox full')
        self.assertEqual(result['category'], 'mailbox_full')
        self.assertIn('邮箱已满', result['message_cn'])

    def test_unknown_user(self):
        result = mailer.classify_recipient_failure(550, '5.1.1 user unknown')
        self.assertEqual(result['category'], 'unknown_user')

    def test_sender_mismatch(self):
        result = mailer.classify_recipient_failure(553, 'mail from must equal authorized user')
        self.assertEqual(result['category'], 'sender')

    def test_unknown_domain_no_mx(self):
        result = mailer.classify_recipient_failure(550, 'No MX Record Found')
        self.assertEqual(result['category'], 'unknown_domain')
        self.assertIn('域名不存在', result['message_cn'])

    def test_unknown_domain_by_status_code(self):
        result = mailer.classify_recipient_failure(550, '5.1.2')
        self.assertEqual(result['category'], 'unknown_domain')


class FakeSMTP:
    def __init__(self, *args, **kwargs):
        self.sent = []
        self.refused = {}

    def login(self, user, password):
        return None

    def sendmail(self, from_addr, recipients, message):
        FakeSMTP.last_from = from_addr
        FakeSMTP.last_recipients = list(recipients)
        FakeSMTP.last_message = message
        if self.refused:
            raise smtplib.SMTPRecipientsRefused(self.refused)
        return {}

    def quit(self):
        return None


class SendMailTests(unittest.TestCase):
    def test_html_alternative_is_sent(self):
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', FakeSMTP):
            result = mailer.send_mail(_smtp_cfg(), ['a@test.com'], '主题', '纯文本',
                                      body_html='<p><u>富文本</u></p>')
        self.assertTrue(result['success'])
        message = email.message_from_string(FakeSMTP.last_message)
        html_parts = [part.get_payload(decode=True).decode('utf-8')
                      for part in message.walk() if part.get_content_type() == 'text/html']
        self.assertTrue(html_parts)
        self.assertIn('<u>', html_parts[0])

    def test_partial_delivery_is_reported(self):
        def factory(*args, **kwargs):
            server = FakeSMTP()
            server.refused = {'bad@test.com': (550, b'5.1.1 user unknown')}
            return server

        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', factory):
            result = mailer.send_mail(_smtp_cfg(), ['good@test.com', 'bad@test.com'],
                                      '主题', '正文')
        self.assertTrue(result['success'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['delivered_count'], 1)
        self.assertEqual(result['failed_recipients'][0]['email'], 'bad@test.com')
        self.assertEqual(result['failed_recipients'][0]['category'], 'unknown_user')

    def test_all_refused_is_failed(self):
        def factory(*args, **kwargs):
            server = FakeSMTP()
            server.refused = {'bad@test.com': (552, b'mailbox full')}
            return server

        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', factory):
            result = mailer.send_mail(_smtp_cfg(), ['bad@test.com'], '主题', '正文')
        self.assertFalse(result['success'])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['delivered_count'], 0)
        self.assertEqual(result['failed_recipients'][0]['category'], 'mailbox_full')


if __name__ == '__main__':
    unittest.main()
