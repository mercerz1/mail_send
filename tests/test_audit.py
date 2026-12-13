# -*- coding: utf-8 -*-
"""审计记录与发送接口回归测试：日志扩展字段不得让发送接口 500。"""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import app
import audit


class AuditRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old_op, self.old_sent = audit.OP_LOG, audit.SENT_LOG
        audit.OP_LOG = os.path.join(self.tmp, 'operation.jsonl')
        audit.SENT_LOG = os.path.join(self.tmp, 'sent_records.jsonl')

    def tearDown(self):
        audit.OP_LOG, audit.SENT_LOG = self.old_op, self.old_sent
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_record_sent_accepts_status_and_sent_id_extra(self):
        record = audit.record_sent(
            'path2_gui', 'J6-1', ['a@test.com'], [], '主题', 'a.xlsx',
            True, 'ok', status='success', sent_id='s_1')
        self.assertEqual(record['status'], 'success')
        self.assertEqual(record['sent_id'], 's_1')
        with open(audit.SENT_LOG, encoding='utf-8') as handle:
            lines = [json.loads(line) for line in handle if line.strip()]
        self.assertEqual(lines[-1]['status'], 'success')


class SendEndpointTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()
        self.tmp = tempfile.mkdtemp()
        self.old_op, self.old_sent = audit.OP_LOG, audit.SENT_LOG
        audit.OP_LOG = os.path.join(self.tmp, 'operation.jsonl')
        audit.SENT_LOG = os.path.join(self.tmp, 'sent_records.jsonl')

    def tearDown(self):
        audit.OP_LOG, audit.SENT_LOG = self.old_op, self.old_sent
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_send_returns_200_when_audit_has_mode_and_status(self):
        config = {'semi_folder': '', 'to_addrs': ['a@test.com'],
                  'paths': {'path2': {}}}
        send_result = {'success': True, 'status': 'success', 'mode': 'smtp',
                       'message': '邮件已发送给 1 位收件人',
                       'delivered_count': 1, 'failed_recipients': []}
        lists = {'factory': '', 'to': ['a@test.com'], 'cc': [], 'source': 'global'}
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app.contacts_store, 'resolve_lists',
                                  return_value=lists), \
                mock.patch.object(app, 'send_with_fallback',
                                  return_value=dict(send_result)), \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_1',
                                                'fingerprint': 'fp'}):
            response = self.client.post('/api/send',
                                        json={'subject': '主题', 'body': '正文'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()['success'])
        with open(audit.SENT_LOG, encoding='utf-8') as handle:
            lines = [json.loads(line) for line in handle if line.strip()]
        self.assertEqual(lines[-1]['mode'], 'smtp')
        self.assertEqual(lines[-1]['status'], 'success')


if __name__ == '__main__':
    unittest.main()
