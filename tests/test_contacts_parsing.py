# -*- coding: utf-8 -*-
"""收件人与通讯录文本解析的离线回归测试。"""
import unittest
from unittest import mock

import contacts_store


class RecipientParsingTests(unittest.TestCase):
    def test_angle_address_is_extracted(self):
        valid, invalid = contacts_store.normalize_emails('张三<zhangsan@x.com>')
        self.assertEqual(valid, ['zhangsan@x.com'])
        self.assertEqual(invalid, [])

    def test_english_display_name_angle_address_is_extracted(self):
        valid, invalid = contacts_store.normalize_emails(
            'mercerz8<user@example.com>')
        self.assertEqual(valid, ['user@example.com'])
        self.assertEqual(invalid, [])

    def test_upsert_factory_accepts_angle_address(self):
        with mock.patch.object(contacts_store, 'load',
                               return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save', side_effect=lambda d: d):
            result = contacts_store.upsert_factory({
                'name': 'J6-1',
                'recipients': 'mercerz8<user@example.com>'})
        self.assertTrue(result['success'], result.get('message'))
        self.assertEqual(result['factory']['recipients'],
                         ['mercerz8 <user@example.com>'])

    def test_factory_keeps_name_factory_and_address(self):
        with mock.patch.object(contacts_store, 'load',
                               return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save', side_effect=lambda d: d):
            result = contacts_store.upsert_factory({
                'name': 'J6-1',
                'recipients': '张三 J6-1 <zhangsan@x.com>\n李四 <lisi@x.com>'})
        self.assertTrue(result['success'], result.get('message'))
        self.assertEqual(result['factory']['recipients'],
                         ['张三 J6-1 <zhangsan@x.com>', '李四 <lisi@x.com>'])

    def test_resolve_lists_exposes_full_entries(self):
        data = contacts_store._empty()
        data['factories'] = [{
            'id': 'f1', 'name': 'J6-1', 'aliases': [], 'note': '',
            'recipients': ['张三 J6-1 <a@x.com>'],
            'cc': ['李四 <b@x.com>'],
        }]
        with mock.patch.object(contacts_store, 'load',
                               return_value=contacts_store._normalize(data)):
            result = contacts_store.resolve_lists('J6-1')
        self.assertEqual(result['to'], ['a@x.com'])
        self.assertEqual(result['cc'], ['b@x.com'])
        self.assertEqual(result['to_entries'], ['张三 J6-1 <a@x.com>'])
        self.assertEqual(result['cc_entries'], ['李四 <b@x.com>'])

    def test_import_factory_contacts_keeps_names_and_factories(self):
        data = contacts_store._normalize({
            'factories': [{
                'id': 'f1', 'name': 'J6-1', 'aliases': [], 'note': '',
                'recipients': ['张三 J6-1 <a@x.com>'],
                'cc': ['李四 <b@x.com>'],
            }],
            'address_book': [],
        })
        saved = {}

        def fake_save(payload):
            saved['data'] = payload
            return payload

        with mock.patch.object(contacts_store, 'load',
                               side_effect=lambda: data), \
             mock.patch.object(contacts_store, 'save', side_effect=fake_save):
            result = contacts_store.import_factory_contacts('J6-1')
        self.assertTrue(result['success'], result.get('message'))
        people = {item['email']: item for item in saved['data']['address_book']}
        self.assertEqual(people['a@x.com']['name'], '张三')
        self.assertEqual(people['a@x.com']['factory'], 'J6-1')
        self.assertEqual(people['b@x.com']['name'], '李四')
        self.assertEqual(people['b@x.com']['role'], '抄送')

    def test_chinese_factory_prefix_and_duplicates(self):
        valid, invalid = contacts_store.normalize_emails(
            '张三 J6-1 <a@x.com>, b@x.com; A@X.COM')
        self.assertEqual(valid, ['a@x.com', 'b@x.com'])
        self.assertEqual(invalid, [])

    def test_contact_lines_split_name_factory_email(self):
        contacts, invalid = contacts_store.parse_contact_lines(
            '张三 J6-1 <a@x.com>\n李四 <b@x.com>')
        self.assertEqual(contacts[0]['name'], '张三')
        self.assertEqual(contacts[0]['factory'], 'J6-1')
        self.assertEqual(contacts[0]['email'], 'a@x.com')
        self.assertEqual(contacts[1]['name'], '李四')
        self.assertEqual(contacts[1]['factory'], '')
        self.assertEqual(invalid, [])

    def test_import_contacts_deduplicates_by_email(self):
        with mock.patch.object(contacts_store, 'load',
                               return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save', side_effect=lambda d: d):
            result = contacts_store.import_contacts(
                '张三 J6-1 <a@x.com>\n张三 J6-1 <A@X.COM>\n李四 <b@x.com>')
        self.assertEqual(result['added'], 2)
        self.assertEqual(result['skipped'], 1)


if __name__ == '__main__':
    unittest.main()
