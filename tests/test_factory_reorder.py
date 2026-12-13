# -*- coding: utf-8 -*-
"""厂区卡片拖拽排序的持久化。"""
import os
import tempfile
import unittest
from unittest import mock

import contacts_store


class FactoryReorderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._patch = mock.patch.object(
            contacts_store, 'CONTACTS_FILE',
            os.path.join(self._tmp.name, 'contacts.json'))
        self._patch.start()
        self.addCleanup(self._patch.stop)
        contacts_store.save({
            'version': 1, 'updated_at': '', 'address_book': [],
            'factories': [
                {'id': 'f_a', 'name': 'A', 'recipients': ['a@x.com'], 'cc': []},
                {'id': 'f_b', 'name': 'B', 'recipients': ['b@x.com'], 'cc': []},
                {'id': 'f_c', 'name': 'C', 'recipients': ['c@x.com'], 'cc': []},
            ],
        })

    def test_reorders_factories_and_persists(self):
        result = contacts_store.reorder_factories(['f_c', 'f_a', 'f_b'])
        self.assertTrue(result['success'])
        self.assertEqual([f['name'] for f in contacts_store.list_factories()],
                         ['C', 'A', 'B'])
        # 重新读取文件后仍然是新顺序
        self.assertEqual([f['id'] for f in contacts_store.load()['factories']],
                         ['f_c', 'f_a', 'f_b'])

    def test_missing_ids_are_appended_in_original_order(self):
        contacts_store.reorder_factories(['f_c'])
        self.assertEqual([f['id'] for f in contacts_store.list_factories()],
                         ['f_c', 'f_a', 'f_b'])

    def test_unknown_ids_are_ignored(self):
        result = contacts_store.reorder_factories(['f_b', 'f_missing', 'f_a', 'f_c'])
        self.assertTrue(result['success'])
        self.assertEqual([f['id'] for f in contacts_store.list_factories()],
                         ['f_b', 'f_a', 'f_c'])

    def test_duplicate_ids_kept_once(self):
        contacts_store.reorder_factories(['f_b', 'f_b', 'f_a', 'f_c'])
        self.assertEqual([f['id'] for f in contacts_store.list_factories()],
                         ['f_b', 'f_a', 'f_c'])

    def test_empty_ids_rejected(self):
        result = contacts_store.reorder_factories([])
        self.assertFalse(result['success'])
        self.assertEqual([f['id'] for f in contacts_store.list_factories()],
                         ['f_a', 'f_b', 'f_c'])


if __name__ == '__main__':
    unittest.main()
