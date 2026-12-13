# -*- coding: utf-8 -*-
"""厂区名单归一化、通讯录导入与全局收件人解析测试。"""
import unittest
from unittest import mock

import app
import contacts_store


class FactoryListTests(unittest.TestCase):
    def test_factory_save_deduplicates_and_removes_cc_overlap(self):
        with mock.patch.object(contacts_store, 'load', return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save', side_effect=lambda d: d):
            result = contacts_store.upsert_factory({
                'name': 'J6-1',
                'recipients': ['A@x.com', 'a@x.com', 'b@x.com'],
                'cc': ['B@X.COM', 'c@x.com'],
            })
        self.assertTrue(result['success'])
        self.assertEqual(result['factory']['recipients'], ['A@x.com', 'b@x.com'])
        self.assertEqual(result['factory']['cc'], ['c@x.com'])

    def test_import_factory_contacts_roles(self):
        factory = {'id': 'f1', 'name': 'J6-1',
                   'recipients': ['a@x.com'], 'cc': ['b@x.com', 'a@x.com']}
        with mock.patch.object(contacts_store, 'list_factories', return_value=[factory]), \
             mock.patch.object(contacts_store, 'load',
                               return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save', side_effect=lambda d: d):
            result = contacts_store.import_factory_contacts('J6-1')
        self.assertTrue(result['success'])
        self.assertEqual(result['added'], 2)

    def test_global_to_addrs_use_angle_parser(self):
        config = {'to_addrs': ['张三<a@x.com>', 'b@x.com']}
        app.normalize_smtp(config)
        self.assertEqual(config['to_addrs'], ['a@x.com', 'b@x.com'])


if __name__ == '__main__':
    unittest.main()
