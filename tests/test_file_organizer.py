# -*- coding: utf-8 -*-
"""半成品文件夹按日期归档：当天文件 → 日期文件夹，旧日期文件夹 → 月度文件夹。"""
import os
import tempfile
import unittest
from datetime import datetime

import file_organizer


class OrganizeFilesTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.folder = self.root.name

    def tearDown(self):
        self.root.cleanup()

    def _touch(self, name, content=b'x'):
        path = os.path.join(self.folder, name)
        with open(path, 'wb') as handle:
            handle.write(content)
        return path

    def test_moves_root_files_into_today_folder(self):
        self._touch('a.xlsx')
        self._touch('b.xls')
        result = file_organizer.organize(
            self.folder, now=datetime(2026, 12, 12, 19, 30))
        self.assertTrue(result['success'])
        self.assertEqual(result['date_folder'], '2026-12-12')
        self.assertEqual(result['moved'], 2)
        self.assertTrue(os.path.isfile(
            os.path.join(self.folder, '2026-12-12', 'a.xlsx')))
        self.assertTrue(os.path.isfile(
            os.path.join(self.folder, '2026-12-12', 'b.xls')))
        self.assertFalse(os.path.isfile(os.path.join(self.folder, 'a.xlsx')))

    def test_second_organize_same_day_merges_into_existing_folder(self):
        os.makedirs(os.path.join(self.folder, '2026-12-12'))
        with open(os.path.join(self.folder, '2026-12-12', 'old.xlsx'), 'wb') as handle:
            handle.write(b'old')
        self._touch('new.xlsx')
        result = file_organizer.organize(
            self.folder, now=datetime(2026, 12, 12, 20, 0))
        self.assertEqual(result['moved'], 1)
        self.assertTrue(os.path.isfile(
            os.path.join(self.folder, '2026-12-12', 'old.xlsx')))
        self.assertTrue(os.path.isfile(
            os.path.join(self.folder, '2026-12-12', 'new.xlsx')))

    def test_moves_previous_date_folders_into_month_folder(self):
        os.makedirs(os.path.join(self.folder, '2026-12-11'))
        os.makedirs(os.path.join(self.folder, '2026-12-10'))
        self._touch('today.xlsx')
        result = file_organizer.organize(
            self.folder, now=datetime(2026, 12, 12, 9, 0))
        self.assertEqual(result['moved'], 1)
        self.assertEqual(sorted(result['archived']),
                         ['2026-12-10', '2026-12-11'])
        self.assertTrue(os.path.isdir(
            os.path.join(self.folder, '2026-12', '2026-12-11')))
        self.assertTrue(os.path.isdir(
            os.path.join(self.folder, '2026-12', '2026-12-10')))
        self.assertFalse(os.path.isdir(
            os.path.join(self.folder, '2026-12-11')))

    def test_month_boundary_uses_date_folder_own_month(self):
        os.makedirs(os.path.join(self.folder, '2026-11-30'))
        result = file_organizer.organize(
            self.folder, now=datetime(2026, 12, 1, 8, 0))
        self.assertIn('2026-11-30', result['archived'])
        self.assertTrue(os.path.isdir(
            os.path.join(self.folder, '2026-11', '2026-11-30')))

    def test_name_collision_keeps_both_files(self):
        target_dir = os.path.join(self.folder, '2026-12-12')
        os.makedirs(target_dir)
        with open(os.path.join(target_dir, 'a.xlsx'), 'wb') as handle:
            handle.write(b'existing')
        self._touch('a.xlsx', b'new')
        result = file_organizer.organize(
            self.folder, now=datetime(2026, 12, 12, 10, 0))
        names = sorted(os.listdir(target_dir))
        self.assertEqual(names, ['a (1).xlsx', 'a.xlsx'])
        self.assertEqual(result['moved'], 1)

    def test_unconfigured_folder_returns_error(self):
        result = file_organizer.organize('')
        self.assertFalse(result['success'])

    def test_does_not_move_existing_month_or_random_folders(self):
        os.makedirs(os.path.join(self.folder, '2026-12'))
        os.makedirs(os.path.join(self.folder, 'keep-me'))
        result = file_organizer.organize(
            self.folder, now=datetime(2026, 12, 12, 10, 0))
        self.assertEqual(result['archived'], [])
        self.assertTrue(os.path.isdir(os.path.join(self.folder, 'keep-me')))


if __name__ == '__main__':
    unittest.main()
