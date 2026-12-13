# -*- coding: utf-8 -*-
"""路径二收件人填写格式回归测试。"""
import unittest

import path2_gui


class RecipientTextTests(unittest.TestCase):
    def test_full_info_uses_entries(self):
        draft = {
            'to_addrs': ['a@x.com', 'b@x.com'],
            'to_entries': ['张三 J6-1 <a@x.com>', '李四 <b@x.com>'],
        }
        self.assertEqual(
            path2_gui.recipient_text(draft, {'fill_full_info': True}),
            '张三 J6-1 <a@x.com>; 李四 <b@x.com>')

    def test_disabled_uses_plain_addresses(self):
        draft = {
            'to_addrs': ['a@x.com', 'b@x.com'],
            'to_entries': ['张三 J6-1 <a@x.com>', '李四 <b@x.com>'],
        }
        self.assertEqual(
            path2_gui.recipient_text(draft, {'fill_full_info': False}),
            'a@x.com; b@x.com')

    def test_missing_entries_falls_back_to_addresses(self):
        draft = {'to_addrs': ['a@x.com']}
        self.assertEqual(
            path2_gui.recipient_text(draft, {'fill_full_info': True}),
            'a@x.com')


class GlobalSettingTests(unittest.TestCase):
    def test_path2_follows_global_fill_full_info(self):
        config = {'fill_full_info': False,
                  'paths': {'path2': {'fill_full_info': True}}}
        self.assertFalse(path2_gui._path2_config(config)['fill_full_info'])

    def test_path2_uses_nested_value_without_global_setting(self):
        config = {'paths': {'path2': {'fill_full_info': False}}}
        self.assertFalse(path2_gui._path2_config(config)['fill_full_info'])


if __name__ == '__main__':
    unittest.main()
