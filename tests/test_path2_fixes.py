# -*- coding: utf-8 -*-
"""路径二 v1.3.6 修复的离线回归测试（不依赖 Foxmail/UIA）。"""
import json
import os
import tempfile
import time
import unittest
from unittest import mock

import path2_gui


class _Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class _Info:
    def __init__(self, control_type='Edit', class_name='', automation_id=''):
        self.control_type = control_type
        self.class_name = class_name
        self.automation_id = automation_id


class _FakeControl:
    def __init__(self, control_type='Edit', class_name='', automation_id='',
                 rect=(0, 0, 100, 100), title=''):
        self.element_info = _Info(control_type, class_name, automation_id)
        self._rect = _Rect(*rect)
        self._title = title
        self.focused = False
        self.clicked = False

    def rectangle(self):
        return self._rect

    def window_text(self):
        return self._title

    def set_focus(self):
        self.focused = True

    def click_input(self):
        self.clicked = True


class _FakeWindow:
    def __init__(self, controls):
        self._controls = controls

    def descendants(self):
        return iter(self._controls)


class BodyFinderTests(unittest.TestCase):
    def test_config_automation_ids_first(self):
        ids = path2_gui._body_automation_ids({
            'body_automation_ids': 'custom_body|fox_html_content_textarea'})
        self.assertEqual(ids[0], 'custom_body')
        self.assertIn('fox_html_content_textarea', ids)

    def test_automation_id_wins_even_if_small(self):
        small = _FakeControl(control_type='Pane', automation_id='fox_html_content_textarea',
                             rect=(0, 0, 50, 50))
        large = _FakeControl(control_type='Document', rect=(0, 0, 800, 500))
        control, method, _ = path2_gui._find_body_target(
            _FakeWindow([small, large]), {'body_wait': 1}, [])
        self.assertIs(control, small)
        self.assertIn('automation_id', method)

    def test_largest_document_is_fallback(self):
        subject = _FakeControl(control_type='Edit', class_name='TFMEdit.UnicodeClass',
                               rect=(0, 0, 600, 28))
        body = _FakeControl(control_type='Document', class_name='Chrome_RenderWidgetHostHWND',
                            rect=(0, 100, 800, 600))
        control, method, _ = path2_gui._find_body_target(
            _FakeWindow([subject, body]), {'body_wait': 1}, [])
        self.assertIs(control, body)
        self.assertEqual(method, 'document/edit-largest')

    def test_no_control_returns_none_after_wait(self):
        started = time.time()
        control, method, diagnostics = path2_gui._find_body_target(
            _FakeWindow([]), {'body_wait': 0.1}, [])
        self.assertIsNone(control)
        self.assertEqual(method, '')
        self.assertEqual(diagnostics, [])
        self.assertGreaterEqual(time.time() - started, 0.9)


class BodyFallbackTests(unittest.TestCase):
    def test_click_and_paste_when_control_missing(self):
        log = []
        with mock.patch.object(path2_gui, '_find_body_target',
                               return_value=(None, '', [])), \
             mock.patch.object(path2_gui, '_dump_window_controls',
                               return_value=([], False)), \
             mock.patch.object(path2_gui, '_ensure_foreground', return_value=True), \
             mock.patch.object(path2_gui.win_utils, 'get_window_rect',
                               return_value=(0, 0, 1000, 800)), \
             mock.patch.object(path2_gui.win_utils, 'click_screen_point',
                               return_value=True) as click, \
             mock.patch.object(path2_gui, '_paste_text', return_value=True):
            ok, error = path2_gui._fill_body_compose(123, object(), '正文', {}, log)
        self.assertTrue(ok, error)
        click.assert_called_once()
        self.assertEqual(click.call_args[0][:2], (500, 463))
        self.assertTrue(any('兼容模式' in line for line in log))

    def test_click_fallback_can_be_disabled(self):
        log = []
        with mock.patch.object(path2_gui, '_find_body_target',
                               return_value=(None, '', [])), \
             mock.patch.object(path2_gui, '_dump_window_controls',
                               return_value=([], False)), \
             mock.patch.object(path2_gui, '_ensure_foreground', return_value=True):
            ok, error = path2_gui._fill_body_compose(
                123, object(), '正文', {'body_click_fallback': False}, log)
        self.assertFalse(ok)
        self.assertIn('未找到正文编辑区', error)


class OwnershipPersistenceTests(unittest.TestCase):
    def _reset(self):
        path2_gui._OWNED_COMPOSES.clear()
        path2_gui._OWNED_META.clear()
        path2_gui._OWNED_LOADED = False

    def test_restart_cleanup_closes_matching_compose(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, 'path2_owned_composes.json')
            self._reset()
            try:
                with mock.patch.object(path2_gui, '_owned_store_path', return_value=path):
                    path2_gui._remember_owned_compose({
                        'hwnd': 4321, 'pid': 88, 'title': '未命名 - 写邮件',
                        'class': 'TFoxComposeForm.UnicodeClass'})
                    self._reset()  # 模拟重启
                    window = {'hwnd': 4321, 'pid': 88, 'title': '未命名 - 写邮件',
                              'class': 'TFoxComposeForm.UnicodeClass'}
                    with mock.patch.object(path2_gui, '_list_composes',
                                           return_value=[window]), \
                         mock.patch.object(path2_gui.win_utils, 'close_window',
                                           return_value=True) as close:
                        log = []
                        ok, cleaned = path2_gui._cleanup_owned_composes(log)
                    self.assertTrue(ok)
                    self.assertTrue(cleaned)
                    close.assert_called_once_with(4321, wait_seconds=2.0)
                    self.assertNotIn(4321, path2_gui._OWNED_COMPOSES)
            finally:
                self._reset()

    def test_reused_hwnd_from_other_pid_is_not_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, 'path2_owned_composes.json')
            self._reset()
            try:
                with mock.patch.object(path2_gui, '_owned_store_path', return_value=path):
                    path2_gui._remember_owned_compose({
                        'hwnd': 4321, 'pid': 88, 'title': '未命名 - 写邮件',
                        'class': 'TFoxComposeForm.UnicodeClass'})
                    self._reset()
                    window = {'hwnd': 4321, 'pid': 99, 'title': '未命名 - 写邮件',
                              'class': 'TFoxComposeForm.UnicodeClass'}
                    with mock.patch.object(path2_gui, '_list_composes',
                                           return_value=[window]), \
                         mock.patch.object(path2_gui.win_utils, 'close_window',
                                           return_value=True) as close:
                        ok, cleaned = path2_gui._cleanup_owned_composes([])
                    self.assertTrue(ok)
                    self.assertFalse(cleaned)
                    close.assert_not_called()
                    self.assertNotIn(4321, path2_gui._OWNED_COMPOSES)
            finally:
                self._reset()

    def test_owned_compose_survives_module_state_reset(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, 'path2_owned_composes.json')
            path2_gui._OWNED_COMPOSES.clear()
            path2_gui._OWNED_META.clear()
            path2_gui._OWNED_LOADED = False
            try:
                with mock.patch.object(path2_gui, '_owned_store_path', return_value=path):
                    path2_gui._remember_owned_compose({
                        'hwnd': 4321, 'pid': 88, 'title': '未命名 - 写邮件',
                        'class': 'TFoxComposeForm.UnicodeClass'})
                    self.assertTrue(os.path.isfile(path))
                    # 模拟程序重启：内存清空后从文件恢复
                    path2_gui._OWNED_COMPOSES.clear()
                    path2_gui._OWNED_META.clear()
                    path2_gui._OWNED_LOADED = False
                    path2_gui._load_owned_composes()
                    self.assertIn(4321, path2_gui._OWNED_COMPOSES)
                    self.assertEqual(path2_gui._OWNED_META[4321]['pid'], 88)
                    with open(path, 'r', encoding='utf-8') as handle:
                        saved = json.load(handle)
                    self.assertEqual(saved['windows'][0]['hwnd'], 4321)
            finally:
                path2_gui._OWNED_COMPOSES.clear()
                path2_gui._OWNED_META.clear()
                path2_gui._OWNED_LOADED = False


if __name__ == '__main__':
    unittest.main()
