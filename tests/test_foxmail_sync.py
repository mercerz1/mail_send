# -*- coding: utf-8 -*-
"""SMTP 发送后同步到 Foxmail「已发送」的 IMAP APPEND 测试。"""
import unittest

import foxmail_sync


def _config(**extra):
    config = {
        'smtp_server': 'smtp.qq.com',
        'smtp_user': 'sender@qq.com',
        'smtp_password': 'secret-auth-code',
        'smtp_timeout': 30,
    }
    config.update(extra)
    return config


class _FakeIMAP:
    instances = []

    def __init__(self, host, port, timeout=15):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.logged_in = False
        self.appended = []
        self.logged_out = False
        _FakeIMAP.instances.append(self)

    def login(self, user, password):
        self.logged_in = (user, password)
        return 'OK', [b'logged in']

    def list(self, *args):
        return 'OK', [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\HasNoChildren \\Sent) "/" "Sent Messages"',
            b'(\\HasNoChildren) "/" "Drafts"',
        ]

    def append(self, folder, flags, date_time, message):
        self.appended.append((folder, flags, date_time, message))
        return 'OK', [b'APPEND completed']

    def logout(self):
        self.logged_out = True
        return 'BYE', []


class ImapSettingsTests(unittest.TestCase):
    def test_qq_smtp_derives_imap_host_and_reuses_credentials(self):
        settings = foxmail_sync.imap_settings(_config())
        self.assertTrue(settings['enabled'])
        self.assertEqual(settings['host'], 'imap.qq.com')
        self.assertEqual(settings['port'], 993)
        self.assertTrue(settings['ssl'])
        self.assertEqual(settings['user'], 'sender@qq.com')
        self.assertEqual(settings['password'], 'secret-auth-code')

    def test_explicit_overrides_are_respected(self):
        settings = foxmail_sync.imap_settings(_config(
            foxmail_sync=False,
            foxmail_imap_host='imap.example.com',
            foxmail_imap_port=143,
            foxmail_imap_folder='Saved',
        ))
        self.assertFalse(settings['enabled'])
        self.assertEqual(settings['host'], 'imap.example.com')
        self.assertEqual(settings['port'], 143)
        self.assertEqual(settings['folder'], 'Saved')


class SentFolderTests(unittest.TestCase):
    def test_finds_special_use_sent_folder(self):
        conn = _FakeIMAP('imap.qq.com', 993)
        self.assertEqual(foxmail_sync.find_sent_folder(conn), 'Sent Messages')

    def test_explicit_folder_is_used(self):
        conn = _FakeIMAP('imap.qq.com', 993)
        self.assertEqual(foxmail_sync.find_sent_folder(conn, '已发送'), '已发送')

    def test_missing_sent_folder_returns_empty(self):
        class _NoSent(_FakeIMAP):
            def list(self, *args):
                return 'OK', [b'(\\HasNoChildren) "/" "INBOX"']

        self.assertEqual(foxmail_sync.find_sent_folder(_NoSent('x', 993)), '')


class SyncSentTests(unittest.TestCase):
    def setUp(self):
        _FakeIMAP.instances = []

    def test_appends_raw_message_to_server_sent_folder(self):
        result = foxmail_sync.sync_sent(
            _config(), b'From: a@qq.com\r\nSubject: test\r\n\r\nbody',
            connection_factory=_FakeIMAP)
        self.assertTrue(result['attempted'])
        self.assertTrue(result['success'], result.get('message'))
        self.assertEqual(result['folder'], 'Sent Messages')
        conn = _FakeIMAP.instances[0]
        self.assertEqual(conn.host, 'imap.qq.com')
        self.assertEqual(conn.port, 993)
        self.assertEqual(conn.logged_in, ('sender@qq.com', 'secret-auth-code'))
        folder, flags, _date, message = conn.appended[0]
        self.assertEqual(folder, 'Sent Messages')
        self.assertIn('\\Seen', flags)
        self.assertIn(b'Subject: test', message)
        self.assertTrue(conn.logged_out)

    def test_disabled_sync_does_not_connect(self):
        result = foxmail_sync.sync_sent(
            _config(foxmail_sync=False), b'raw',
            connection_factory=_FakeIMAP)
        self.assertFalse(result['attempted'])
        self.assertTrue(result['skipped'])
        self.assertEqual(_FakeIMAP.instances, [])

    def test_missing_credentials_skips_without_leaking_password(self):
        config = _config(smtp_password='')
        result = foxmail_sync.sync_sent(config, b'raw', connection_factory=_FakeIMAP)
        self.assertFalse(result['attempted'])
        self.assertNotIn('secret-auth-code', str(result))

    def test_append_failure_returns_failure_and_logs_out(self):
        class _RejectAppend(_FakeIMAP):
            def append(self, folder, flags, date_time, message):
                raise RuntimeError('APPEND rejected')

        result = foxmail_sync.sync_sent(
            _config(), b'raw', connection_factory=_RejectAppend)
        self.assertTrue(result['attempted'])
        self.assertFalse(result['success'])
        self.assertIn('APPEND rejected', result['message'])
        self.assertNotIn('secret-auth-code', result['message'])
        self.assertTrue(_RejectAppend.instances[0].logged_out)


if __name__ == '__main__':
    unittest.main()
