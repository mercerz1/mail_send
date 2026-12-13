# -*- coding: utf-8 -*-
"""厂区文件名匹配测试（含 IPQC 命名与重叠编码）。"""
import unittest
from unittest import mock

import contacts_store


class FactoryMatchingTests(unittest.TestCase):
    def test_ipqc_filename_matches_code_prefix(self):
        factories = [{'name': 'J6-1研发线', 'aliases': [], 'recipients': [], 'cc': []}]
        with mock.patch.object(contacts_store, 'list_factories', return_value=factories):
            self.assertEqual(
                contacts_store.match_factory(
                    'J6-1加硬硝酸钾测试结果20261212-IPQC10点30分送样.xlsx'),
                'J6-1研发线')

    def test_longer_code_wins(self):
        factories = [
            {'name': 'J6-1', 'aliases': [], 'recipients': [], 'cc': []},
            {'name': 'J6-10研发线', 'aliases': [], 'recipients': [], 'cc': []},
        ]
        with mock.patch.object(contacts_store, 'list_factories', return_value=factories):
            self.assertEqual(contacts_store.match_factory('J6-10测试结果.xlsx'),
                             'J6-10研发线')

    def test_alias_matches(self):
        factories = [{'name': 'J6-1研发线', 'aliases': ['一线'], 'recipients': [], 'cc': []}]
        with mock.patch.object(contacts_store, 'list_factories', return_value=factories):
            self.assertEqual(contacts_store.match_factory('一线IPQC结果.xlsx'), 'J6-1研发线')


if __name__ == '__main__':
    unittest.main()
