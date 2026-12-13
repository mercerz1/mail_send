# -*- coding: utf-8 -*-
"""富文本正文结构测试：SMTP MIME 与 EML 均需同时包含纯文本和 HTML。"""
import os
import re
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from unittest import mock

import mailer
import path1_eml
import path2_gui
import win_utils


class _FakeSMTP:
    last_message = ''

    def __init__(self, *args, **kwargs):
        pass

    def login(self, user, password):
        return None

    def sendmail(self, from_addr, recipients, message):
        _FakeSMTP.last_message = message
        return {}

    def quit(self):
        return None


class RichBodyTests(unittest.TestCase):
    def test_smtp_message_has_plain_and_html(self):
        cfg = {
            'smtp_server': 'smtp.test.com', 'smtp_port': 465, 'smtp_ssl': True,
            'smtp_starttls': False, 'smtp_user': '', 'smtp_password': '',
            'from_addr': 'sender@test.com', 'smtp_timeout': 5,
            'smtp_local_hostname': '',
        }
        with mock.patch.object(mailer.smtplib, 'SMTP_SSL', _FakeSMTP):
            result = mailer.send_mail(cfg, ['a@test.com'], '主题', '正文',
                                      body_html='<p><u>正文</u></p>')
        self.assertTrue(result['success'])
        self.assertIn('text/plain', _FakeSMTP.last_message)
        self.assertIn('text/html', _FakeSMTP.last_message)

    def test_eml_has_html_alternative(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = path1_eml.build_eml(
                '主题', '正文', [], tmp, 'sender@test.com', ['a@test.com'],
                body_html='<p><u>正文</u></p>')
            self.assertTrue(result['success'])
            with open(result['path'], 'rb') as handle:
                message = BytesParser(policy=policy.default).parse(handle)
        html_parts = [part for part in message.walk()
                      if part.get_content_type() == 'text/html']
        self.assertTrue(html_parts)
        self.assertIn('<u>正文</u>', html_parts[0].get_content())

    def test_cf_html_offsets_point_to_fragment(self):
        payload = win_utils._build_cf_html('<p>正文</p>', '正文')
        header = payload.split(b'<html>', 1)[0].decode('ascii')

        def offset(name):
            return int(re.search(name + r':(\d+)', header).group(1))

        start_html = offset('StartHTML')
        end_html = offset('EndHTML')
        start_fragment = offset('StartFragment')
        end_fragment = offset('EndFragment')
        self.assertEqual(payload[start_html:start_html + 6], b'<html>')
        self.assertEqual(end_html, len(payload))
        self.assertEqual(payload[start_fragment - len(b'<!--StartFragment-->'):start_fragment],
                         b'<!--StartFragment-->')
        self.assertEqual(payload[start_fragment:end_fragment].decode('utf-8'),
                         '<p>正文</p>')
        self.assertEqual(payload[end_fragment:end_fragment + len(b'<!--EndFragment-->')],
                         b'<!--EndFragment-->')

    def test_fill_body_prefers_html(self):
        class Target:
            def set_focus(self):
                pass

        with mock.patch.object(path2_gui, '_find_body_target',
                               return_value=(Target(), 'test', [])), \
                mock.patch.object(path2_gui, '_ensure_foreground', return_value=True), \
                mock.patch.object(path2_gui, '_paste_html', return_value=True) as paste_html:
            ok, error = path2_gui._fill_body_compose(
                123, None, '正文', {}, [], body_html='<p>正文</p>')
        self.assertTrue(ok, error)
        paste_html.assert_called_once_with('<p>正文</p>', '正文', expected_hwnd=123)

    def test_html_clipboard_failure_falls_back_to_text(self):
        class Target:
            def set_focus(self):
                pass

        with mock.patch.object(path2_gui, '_find_body_target',
                               return_value=(Target(), 'test', [])), \
                mock.patch.object(path2_gui, '_ensure_foreground', return_value=True), \
                mock.patch.object(path2_gui.win_utils, 'set_clipboard_html',
                                  return_value=False), \
                mock.patch.object(path2_gui, '_paste_text', return_value=True) as paste_text:
            ok, error = path2_gui._fill_body_compose(
                123, None, '正文', {}, [], body_html='<p>正文</p>')
        self.assertTrue(ok, error)
        paste_text.assert_called_once_with('正文', 123)


if __name__ == '__main__':
    unittest.main()
