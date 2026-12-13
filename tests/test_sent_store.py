# -*- coding: utf-8 -*-
"""已发送文件指纹存储测试。"""
import os
import tempfile
import unittest
from unittest import mock

import sent_store


class SentStoreTests(unittest.TestCase):
    def test_fingerprint_and_success_marking(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'a.xlsx')
            with open(path, 'wb') as f:
                f.write(b'hello')
            with mock.patch.object(sent_store, 'SENT_FILE', os.path.join(tmp, 'sent.json')):
                fp = sent_store.fingerprint_file(path)
                self.assertTrue(fp.startswith('sha256:'))
                record = sent_store.mark_sent(path, 'J6-1', ['a@x.com'], [], '主题',
                                              '正文', '<p>正文</p>', 'smtp')
                self.assertTrue(sent_store.is_sent(fp))
                self.assertEqual(sent_store.find(record['sent_id'])['file_name'], 'a.xlsx')

    def test_partial_is_not_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'a.xlsx')
            with open(path, 'wb') as f:
                f.write(b'hello')
            with mock.patch.object(sent_store, 'SENT_FILE', os.path.join(tmp, 'sent.json')):
                fp = sent_store.fingerprint_file(path)
                sent_store.mark_sent(path, 'J6-1', ['a@x.com'], [], '主题',
                                     '正文', '', 'smtp', status='partial')
                self.assertFalse(sent_store.is_sent(fp))

    def test_apply_bounce_failures_updates_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(sent_store, 'SENT_FILE', os.path.join(tmp, 'sent.json')):
                record = sent_store.mark_sent(
                    '', 'J6-1', ['good@test.com', 'bad@ab93.com'], [],
                    '主题', '正文', '', 'smtp', status='success')
                sent_store.apply_bounce_failures(record['sent_id'], [{
                    'email': 'bad@ab93.com', 'category': 'unknown_domain',
                    'message_cn': '收件人邮箱所属域名不存在（无 MX 记录），邮件无法送达',
                    'code': 550, 'reason': '550 No MX Record Found'}])
                saved = sent_store.find(record['sent_id'])
        self.assertEqual(saved['status'], 'partial')
        self.assertEqual(saved['failures'][0]['email'], 'bad@ab93.com')
        self.assertIn('域名不存在', saved['message'])

    def test_apply_bounce_failures_all_bounced_marks_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(sent_store, 'SENT_FILE', os.path.join(tmp, 'sent.json')):
                record = sent_store.mark_sent(
                    '', 'J6-1', ['bad@ab93.com'], [],
                    '主题', '正文', '', 'smtp', status='success')
                sent_store.apply_bounce_failures(record['sent_id'], [{
                    'email': 'bad@ab93.com', 'category': 'unknown_domain',
                    'message_cn': '域名不存在', 'code': 550, 'reason': ''}])
                saved = sent_store.find(record['sent_id'])
        self.assertEqual(saved['status'], 'failed')

    def test_apply_bounce_failures_ignores_unknown_sent_id(self):
        self.assertIsNone(sent_store.apply_bounce_failures('s_missing', []))


if __name__ == '__main__':
    unittest.main()
