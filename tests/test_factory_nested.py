# -*- coding: utf-8 -*-
"""叠加厂别文件名匹配：主要厂别-嵌套厂别1；嵌套厂别2。"""
import unittest
from unittest import mock

import contacts_store


def _factory(name, nested=None, aliases=None):
    return {
        'name': name, 'aliases': list(aliases or []),
        'nested_factories': list(nested or []),
        'recipients': [], 'cc': [],
    }


class NestedRuleParsingTests(unittest.TestCase):
    def test_compact_rule_with_main_prefix_is_parsed(self):
        self.assertEqual(
            contacts_store.parse_nested_factories('J6-6', 'J6-6-J10-1；J10-2'),
            ['J10-1', 'J10-2'])

    def test_plain_nested_list_and_deduplication(self):
        self.assertEqual(
            contacts_store.parse_nested_factories('J6-6', 'J10-1，j10-1；J10-2'),
            ['J10-1', 'J10-2'])

    def test_main_factory_itself_is_ignored(self):
        self.assertEqual(
            contacts_store.parse_nested_factories('J6-6', 'J6-6;j10-9'),
            ['J10-9'])

    def test_upsert_persists_nested_factories(self):
        with mock.patch.object(
                contacts_store, 'load',
                return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save',
                               side_effect=lambda d: d):
            result = contacts_store.upsert_factory({
                'name': 'J6-6', 'recipients': '', 'cc': '',
                'nested': 'J6-6-J10-1；J10-2',
            })
        self.assertTrue(result['success'], result.get('message'))
        self.assertEqual(result['factory']['nested_factories'],
                         ['J10-1', 'J10-2'])


class KeyValueNestedRuleTests(unittest.TestCase):
    def test_key_value_rule_is_parsed_with_multiple_values(self):
        rules = contacts_store.parse_nested_rules(
            'J6-6研发线', "'J6-6研发线':'J10-1';'J10-2'")
        self.assertEqual(rules, [{
            'main': 'J6-6研发线', 'nested': ['J10-1', 'J10-2'],
        }])

    def test_key_value_supports_fullwidth_colon_and_quotes(self):
        rules = contacts_store.parse_nested_rules(
            'J6-6研发线', '‘J6-6研发线’：“J10-1”；“J10-2”')
        self.assertEqual(rules, [{
            'main': 'J6-6研发线', 'nested': ['J10-1', 'J10-2'],
        }])

    def test_key_value_rule_feeds_legacy_nested_field(self):
        self.assertEqual(
            contacts_store.parse_nested_factories(
                'J6-6研发线', "'J6-6研发线':'J10-1'"),
            ['J10-1'])

    def test_multiple_key_value_rules_are_kept_separately(self):
        self.assertEqual(
            contacts_store.parse_nested_rules(
                '', "'A':'B';'C':'D';'D'"),
            [{'main': 'A', 'nested': ['B']},
             {'main': 'C', 'nested': ['D']}])

    def test_normalize_derives_rules_from_legacy_field(self):
        data = contacts_store._normalize({
            'factories': [{
                'id': 'f1', 'name': 'J6-6研发线', 'aliases': [],
                'nested_factories': ['J10-1'], 'recipients': [], 'cc': [],
            }],
            'address_book': [],
        })
        self.assertEqual(data['factories'][0]['nested_rules'], [{
            'main': 'J6-6研发线', 'nested': ['J10-1'],
        }])

    def test_upsert_persists_structured_nested_rules(self):
        with mock.patch.object(
                contacts_store, 'load',
                return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save',
                               side_effect=lambda d: d):
            result = contacts_store.upsert_factory({
                'name': 'J6-6研发线', 'recipients': '', 'cc': '',
                'nested': "'J6-6研发线':'J10-1';'J10-2'",
            })
        self.assertTrue(result['success'], result.get('message'))
        self.assertEqual(result['factory']['nested_rules'], [{
            'main': 'J6-6研发线', 'nested': ['J10-1', 'J10-2'],
        }])


class NestedMatchingTests(unittest.TestCase):
    def _factories(self):
        return [
            _factory('J6-6研发线', nested=['J10-1', 'J10-2']),
            _factory('J10-1'),
            _factory('J10-2'),
        ]

    def _key_value_factories(self):
        j66 = _factory('J6-6研发线')
        j66['nested_rules'] = [{
            'main': 'J6-6研发线', 'nested': ['J10-1', 'J10-2'],
        }]
        return [j66, _factory('J10-1'), _factory('J10-2')]

    def test_key_value_rule_extracts_trailing_nested_factory(self):
        filename = 'J6-6研发线加硬硝酸钾测试结果20261118-IPQC送样_J10-1.xlsx'
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=self._key_value_factories()):
            self.assertEqual(contacts_store.match_factory(filename), 'J10-1')

    def test_key_value_rule_works_without_separator(self):
        filename = 'J6-6研发线加硬硝酸钾测试结果20261118-IPQC送样J10-1.xlsx'
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=self._key_value_factories()):
            self.assertEqual(contacts_store.match_factory(filename), 'J10-1')

    def test_reversed_key_value_rule_still_recognizes_main_factory(self):
        j101 = _factory('J10-1')
        j101['nested_rules'] = [{
            'main': 'J10-1', 'nested': ['J6-6研发线'],
        }]
        factories = [j101, _factory('J6-6研发线')]
        filename = 'J6-6研发线加硬硝酸钾测试结果20261118-IPQC送样_J10-1.xlsx'
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=factories):
            self.assertEqual(contacts_store.match_factory(filename), 'J10-1')

    def test_trailing_nested_factory_wins_over_longer_main_name(self):
        filename = 'J6-6研发线加硬硝酸钾测试结果20261118-IPQC送样_J10-1.xlsx'
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=self._factories()):
            self.assertEqual(contacts_store.match_factory(filename), 'J10-1')

    def test_multiple_nested_factories_pick_trailing_one(self):
        filename = 'J6-6研发线加硬硝酸钾测试结果20261118-时点分送样_J10-2.xlsx'
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=self._factories()):
            self.assertEqual(contacts_store.match_factory(filename), 'J10-2')

    def test_nested_before_main_is_not_the_effective_factory(self):
        filename = 'J10-1_J6-6研发线加硬硝酸钾测试结果20261118-IPQC送样_.xlsx'
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=self._factories()):
            self.assertEqual(contacts_store.match_factory(filename),
                             'J6-6研发线')

    def test_unconfigured_nested_factory_does_not_override(self):
        factories = [_factory('J6-6研发线', nested=['J99-9'])]
        filename = 'J6-6研发线测试结果20261118-IPQC送样_J99-9.xlsx'
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=factories):
            self.assertEqual(contacts_store.match_factory(filename),
                             'J6-6研发线')

    def test_nested_factory_alias_is_recognized(self):
        factories = [
            _factory('J6-6研发线', nested=['J10-1']),
            _factory('J10-1', aliases=['十号一线']),
        ]
        filename = 'J6-6研发线测试结果20261118-IPQC送样_十号一线.xlsx'
        with mock.patch.object(contacts_store, 'list_factories',
                               return_value=factories):
            self.assertEqual(contacts_store.match_factory(filename), 'J10-1')


if __name__ == '__main__':
    unittest.main()
