# -*- coding: utf-8 -*-
"""已发送 API、重发与通讯录导入 API 契约测试。"""
import unittest
from unittest import mock

import app


class SentApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()
        self.config = {'semi_folder': 'C:/tmp', 'paths': {'path2': {}}, 'to_addrs': []}

    def test_sent_files_returns_records(self):
        records = [{'sent_id': 's_1', 'file_name': 'a.xlsx'}]
        with mock.patch.object(app, 'CONFIG', self.config), \
                mock.patch.object(app.sent_store, 'list_records', return_value=records):
            response = self.client.get('/api/sent/files')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['records'], records)

    def test_resend_missing_file_returns_404(self):
        record = {'sent_id': 's_1', 'file_name': 'a.xlsx', 'fingerprint': 'sha256:old'}
        with mock.patch.object(app, 'CONFIG', self.config), \
                mock.patch.object(app.sent_store, 'find', return_value=record), \
                mock.patch.object(app, 'safe_attachment_path', return_value=None):
            response = self.client.post('/api/sent/resend', json={'sent_id': 's_1'})
        self.assertEqual(response.status_code, 404)

    def test_resend_changed_file_requires_confirmation(self):
        record = {'sent_id': 's_1', 'file_name': 'a.xlsx', 'fingerprint': 'sha256:old'}
        with mock.patch.object(app, 'CONFIG', self.config), \
                mock.patch.object(app.sent_store, 'find', return_value=record), \
                mock.patch.object(app, 'safe_attachment_path', return_value='C:/tmp/a.xlsx'), \
                mock.patch.object(app.sent_store, 'fingerprint_file',
                                  return_value='sha256:new'):
            response = self.client.post('/api/sent/resend', json={'sent_id': 's_1'})
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.get_json()['requires_confirmation'])

    def test_resend_failed_target_only_failed_addresses(self):
        record = {
            'sent_id': 's_1', 'file_name': 'a.xlsx', 'fingerprint': 'sha256:same',
            'status': 'partial', 'factory': 'J6-1',
            'to': ['ok@test.com'], 'cc': ['cc@test.com'],
            'subject': '主题', 'body': '正文', 'body_html': '',
            'failed_recipients': [{'email': 'bad@test.com', 'category': 'mailbox_full'}],
        }
        captured = {}

        def fake_send(draft, allow_fallback=True, record=True):
            captured['draft'] = draft
            return {'success': True, 'status': 'success', 'sent_id': 's_new',
                    'message': 'ok', 'failed_recipients': []}

        with mock.patch.object(app, 'CONFIG', self.config), \
                mock.patch.object(app.sent_store, 'find', return_value=record), \
                mock.patch.object(app, 'safe_attachment_path', return_value='C:/tmp/a.xlsx'), \
                mock.patch.object(app.sent_store, 'fingerprint_file',
                                  return_value='sha256:same'), \
                mock.patch.object(app, 'send_with_fallback', side_effect=fake_send), \
                mock.patch.object(app.audit, 'record_sent'):
            response = self.client.post('/api/sent/resend',
                                        json={'sent_id': 's_1', 'resend_target': 'failed'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured['draft']['to_addrs'], ['bad@test.com'])
        self.assertEqual(captured['draft']['cc_addrs'], [])
        self.assertEqual(response.get_json()['sent_id'], 's_new')


class SentStatusApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_status_returns_failures_without_credentials(self):
        record = {
            'sent_id': 's_1', 'status': 'partial', 'message': '收到退信',
            'to': ['ok@test.com', 'bad@ab93.com'], 'cc': [],
            'smtp_password': 'should-not-leak',
            'failures': [{'email': 'bad@ab93.com', 'category': 'unknown_domain',
                          'message_cn': '收件人邮箱所属域名不存在，邮件无法送达',
                          'code': 550, 'reason': 'No MX Record Found'}],
        }
        with mock.patch.object(app.sent_store, 'find', return_value=record):
            response = self.client.get('/api/sent/status?sent_id=s_1')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload['status'], 'partial')
        self.assertEqual(payload['failures'][0]['email'], 'bad@ab93.com')
        self.assertIn('域名不存在', payload['failures'][0]['message_cn'])
        self.assertEqual(payload['delivered_count'], 1)
        body = response.get_data(as_text=True).lower()
        self.assertNotIn('should-not-leak', body)
        self.assertNotIn('password', body)

    def test_unknown_sent_id_returns_404(self):
        with mock.patch.object(app.sent_store, 'find', return_value=None):
            response = self.client.get('/api/sent/status?sent_id=nope')
        self.assertEqual(response.status_code, 404)


class FactoryReorderApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_reorder_persists_given_ids(self):
        result = {'success': True, 'message': 'ok', 'factories': []}
        with mock.patch.object(app.contacts_store, 'reorder_factories',
                               return_value=result) as reorder, \
                mock.patch.object(app.audit, 'log_event'):
            response = self.client.post('/api/contacts/factories/reorder',
                                        json={'ids': ['f_c', 'f_a']})
        self.assertEqual(response.status_code, 200)
        reorder.assert_called_once_with(['f_c', 'f_a'])

    def test_non_list_ids_returns_400_without_store_call(self):
        with mock.patch.object(app.contacts_store, 'reorder_factories') as reorder, \
                mock.patch.object(app.audit, 'log_event'):
            response = self.client.post('/api/contacts/factories/reorder',
                                        json={'ids': 'f_c'})
        self.assertEqual(response.status_code, 400)
        reorder.assert_not_called()

    def test_store_failure_returns_400(self):
        result = {'success': False, 'message': '排序列表不能为空'}
        with mock.patch.object(app.contacts_store, 'reorder_factories',
                               return_value=result), \
                mock.patch.object(app.audit, 'log_event'):
            response = self.client.post('/api/contacts/factories/reorder',
                                        json={'ids': []})
        self.assertEqual(response.status_code, 400)


class FilesApiTypeTests(unittest.TestCase):
    def test_files_api_exposes_file_type(self):
        import os
        import tempfile
        client = app.app.test_client()
        with tempfile.TemporaryDirectory() as folder:
            name = 'J6-1测试20261212-时点分送样_J10-1.xlsx'
            with open(os.path.join(folder, name), 'wb') as handle:
                handle.write(b'x')
            config = {'semi_folder': folder, 'paths': {}, 'to_addrs': []}
            with mock.patch.object(app, 'CONFIG', config), \
                    mock.patch.object(app.sent_store, 'list_records',
                                      return_value=[]), \
                    mock.patch.object(app.contacts_store, 'list_factories',
                                      return_value=[]):
                response = client.get('/api/files')
        self.assertEqual(response.status_code, 200)
        item = response.get_json()['files'][0]
        self.assertEqual(item['file_type'], 'bulk')
        self.assertEqual(item['file_type_label'], '大货生产文件')


class ImportApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_import_contacts_returns_added(self):
        result = {'success': True, 'message': 'ok', 'added': 2,
                  'updated': 0, 'skipped': 0, 'invalid': []}
        with mock.patch.object(app.contacts_store, 'import_contacts',
                               return_value=result) as importer:
            response = self.client.post('/api/contacts/import_contacts',
                                        json={'text': '张三 <a@x.com>', 'default_factory': 'J6-1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['added'], 2)
        importer.assert_called_once_with('张三 <a@x.com>', 'J6-1')

    def test_import_factory_returns_added(self):
        result = {'success': True, 'message': 'ok', 'added': 3,
                  'updated': 0, 'skipped': 0, 'invalid': []}
        with mock.patch.object(app.contacts_store, 'import_factory_contacts',
                               return_value=result) as importer:
            response = self.client.post('/api/contacts/import_factory',
                                        json={'factory': 'J6-1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['added'], 3)
        importer.assert_called_once_with('J6-1')


class FilesApiTests(unittest.TestCase):
    def test_files_marks_already_sent(self):
        client = app.app.test_client()
        config = {'semi_folder': 'C:/tmp', 'paths': {}, 'to_addrs': []}
        records = [{'sent_id': 's_1', 'fingerprint': 'sha256:fp', 'status': 'success'}]
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app, 'list_factory_files',
                                  return_value=[{'name': 'a.xlsx'}]), \
                mock.patch.object(app.contacts_store, 'list_factories', return_value=[]), \
                mock.patch.object(app.sent_store, 'fingerprint_file',
                                  return_value='sha256:fp'), \
                mock.patch.object(app.sent_store, 'list_records', return_value=records):
            response = client.get('/api/files')
        item = response.get_json()['files'][0]
        self.assertTrue(item['already_sent'])
        self.assertEqual(item['sent_id'], 's_1')
        self.assertEqual(item['fingerprint'], 'sha256:fp')


class FilesOrganizeApiTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_organize_calls_file_organizer_with_semi_folder(self):
        folder = 'C:/tmp/semi'
        result = {'success': True, 'date_folder': '2026-12-12',
                  'moved': 3, 'archived': [], 'message': '已整理'}
        with mock.patch.object(app, 'CONFIG', {'semi_folder': folder, 'paths': {}}), \
                mock.patch.object(app.file_organizer, 'organize',
                                  return_value=result) as organizer, \
                mock.patch.object(app.audit, 'log_event'):
            response = self.client.post('/api/files/organize')
        self.assertEqual(response.status_code, 200)
        organizer.assert_called_once_with(folder)
        self.assertEqual(response.get_json()['moved'], 3)

    def test_organize_without_folder_returns_400(self):
        with mock.patch.object(app, 'CONFIG', {'semi_folder': '', 'paths': {}}), \
                mock.patch.object(app.audit, 'log_event'):
            response = self.client.post('/api/files/organize')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()['success'])


class PageRoutesTests(unittest.TestCase):
    def test_backup_path_page_is_served(self):
        client = app.app.test_client()
        response = client.get('/path2')
        self.assertEqual(response.status_code, 200)
        self.assertIn('备用发送路径', response.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
