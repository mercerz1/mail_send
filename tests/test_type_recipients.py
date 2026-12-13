# -*- coding: utf-8 -*-
"""按文件类型选择收件人名单。

规则：IPQC 文件优先使用「厂区名+IPQC」伴生厂区（如 J6-1 → J6-1IPQC）
的收件人/抄送；伴生厂区不存在或为空时回退原厂区名单。大货/未识别类型
始终使用原厂区名单，因此没有 IPQC 文件的厂区无需任何额外配置。
"""
import unittest
from unittest import mock
from urllib.parse import quote

import app
import contacts_store


def _factory(name, recipients=(), cc=(), aliases=()):
    return {'name': name, 'aliases': list(aliases),
            'nested_factories': [], 'recipients': list(recipients),
            'cc': list(cc)}


class TypeCompanionResolutionTests(unittest.TestCase):
    def setUp(self):
        self.factories = [
            _factory('J6-1', recipients=['bulk@test.com'],
                     cc=['bulkcc@test.com']),
            _factory('J6-1IPQC', recipients=['ipqc@test.com'],
                     cc=['ipqccc@test.com']),
            _factory('J6-2研发线', recipients=['line@test.com']),
        ]

    def _resolve(self, name, file_type):
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=self.factories):
            return contacts_store.resolve_lists(name, file_type=file_type)

    def test_ipqc_file_uses_companion_factory_list(self):
        result = self._resolve('J6-1', 'ipqc')
        self.assertEqual(result['to'], ['ipqc@test.com'])
        self.assertEqual(result['cc'], ['ipqccc@test.com'])
        self.assertEqual(result['factory'], 'J6-1')
        self.assertEqual(result['recipient_factory'], 'J6-1IPQC')
        self.assertTrue(result['type_routed'])
        self.assertEqual(result['source'], 'factory')

    def test_bulk_file_uses_base_factory_list(self):
        result = self._resolve('J6-1', 'bulk')
        self.assertEqual(result['to'], ['bulk@test.com'])
        self.assertEqual(result['recipient_factory'], 'J6-1')
        self.assertFalse(result['type_routed'])

    def test_unknown_type_uses_base_factory_list(self):
        result = self._resolve('J6-1', '')
        self.assertEqual(result['to'], ['bulk@test.com'])
        self.assertEqual(result['recipient_factory'], 'J6-1')

    def test_missing_companion_falls_back_to_base(self):
        result = self._resolve('J6-2研发线', 'ipqc')
        self.assertEqual(result['to'], ['line@test.com'])
        self.assertEqual(result['recipient_factory'], 'J6-2研发线')
        self.assertFalse(result['type_routed'])

    def test_companion_name_with_dash_is_recognized(self):
        self.factories.append(
            _factory('J6-3-IPQC', recipients=['dash@test.com']))
        self.factories.append(_factory('J6-3', recipients=['base3@test.com']))
        result = self._resolve('J6-3', 'ipqc')
        self.assertEqual(result['to'], ['dash@test.com'])
        self.assertEqual(result['recipient_factory'], 'J6-3-IPQC')

    def test_companion_lookup_uses_ascii_factory_code(self):
        # 厂区名带中文后缀时，允许用纯编码命名伴生名单：J6-2研发线 → J6-2IPQC
        self.factories.append(
            _factory('J6-2IPQC', recipients=['code@test.com']))
        result = self._resolve('J6-2研发线', 'ipqc')
        self.assertEqual(result['to'], ['code@test.com'])
        self.assertEqual(result['recipient_factory'], 'J6-2IPQC')

    def test_empty_companion_falls_back_to_base(self):
        self.factories.append(_factory('J6-4IPQC'))
        self.factories.append(_factory('J6-4', recipients=['base4@test.com']))
        result = self._resolve('J6-4', 'ipqc')
        self.assertEqual(result['to'], ['base4@test.com'])
        self.assertEqual(result['recipient_factory'], 'J6-4')

    def test_global_fallback_ignores_type(self):
        result = self._resolve('', 'ipqc')
        # 未匹配厂区时无 fallback_to，结果为 empty；不应报错或路由
        self.assertEqual(result['source'], 'empty')
        self.assertEqual(result['recipient_factory'], '')


class ApplyRecipientsTypeTests(unittest.TestCase):
    def setUp(self):
        self.factories = [
            _factory('J6-1', recipients=['bulk@test.com']),
            _factory('J6-1IPQC', recipients=['ipqc@test.com']),
        ]
        self.config = {'to_addrs': [], 'semi_folder': 'C:/tmp'}

    def _apply(self, attachment):
        draft = {}
        with mock.patch.object(app, 'CONFIG', self.config), \
                mock.patch.object(contacts_store, 'list_factories',
                                  return_value=self.factories):
            lists = app.apply_recipients(draft, {
                'factory': 'J6-1', 'attachment': attachment})
        return draft, lists

    def test_ipqc_attachment_routes_to_companion(self):
        draft, lists = self._apply(
            'J6-1测试结果20261212-IPQC送样_J10-1.xlsx')
        self.assertEqual(draft['to_addrs'], ['ipqc@test.com'])
        self.assertEqual(draft['recipient_factory'], 'J6-1IPQC')
        self.assertEqual(draft['file_type'], 'ipqc')
        self.assertTrue(draft['type_routed'])
        self.assertEqual(lists['to'], ['ipqc@test.com'])

    def test_bulk_attachment_uses_base_list(self):
        draft, _ = self._apply(
            'J6-1测试结果20261212-时点分送样_J10-1.xlsx')
        self.assertEqual(draft['to_addrs'], ['bulk@test.com'])
        self.assertEqual(draft['recipient_factory'], 'J6-1')
        self.assertEqual(draft['file_type'], 'bulk')
        self.assertFalse(draft['type_routed'])


class ResolveApiTypeTests(unittest.TestCase):
    def test_resolve_api_uses_file_name_for_type(self):
        factories = [
            _factory('J6-1', recipients=['bulk@test.com']),
            _factory('J6-1IPQC', recipients=['ipqc@test.com']),
        ]
        client = app.app.test_client()
        file_name = 'J6-1测试结果20261212-IPQC送样_J10-1.xlsx'
        with mock.patch.object(app, 'CONFIG', {'to_addrs': []}), \
                mock.patch.object(contacts_store, 'list_factories',
                                  return_value=factories):
            response = client.get(
                '/api/contacts/resolve?factory=J6-1&file=' +
                quote(file_name))
        data = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['to'], ['ipqc@test.com'])
        self.assertEqual(data['recipient_factory'], 'J6-1IPQC')

    def test_resolve_api_accepts_explicit_file_type(self):
        factories = [
            _factory('J6-1', recipients=['bulk@test.com']),
            _factory('J6-1IPQC', recipients=['ipqc@test.com']),
        ]
        client = app.app.test_client()
        with mock.patch.object(app, 'CONFIG', {'to_addrs': []}), \
                mock.patch.object(contacts_store, 'list_factories',
                                  return_value=factories):
            response = client.get(
                '/api/contacts/resolve?factory=J6-1&file_type=ipqc')
        self.assertEqual(response.get_json()['to'], ['ipqc@test.com'])


if __name__ == '__main__':
    unittest.main()
