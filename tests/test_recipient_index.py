# -*- coding: utf-8 -*-
"""收件人高效索引：精确去重、布隆快速否定与十万级性能测试。"""
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

import contacts_store
import recipient_index


class RecipientIndexTests(unittest.TestCase):
    def test_exact_membership_is_case_insensitive_and_keeps_entry(self):
        index = recipient_index.RecipientIndex()
        self.assertTrue(index.add('张三 <A@X.com>', 'A@X.com'))
        self.assertFalse(index.add('李四 <a@x.com>', 'a@x.com'))
        self.assertEqual(len(index), 1)
        self.assertTrue(index.contains('a@x.com'))
        self.assertTrue(index.contains('A@X.COM'))
        self.assertFalse(index.contains('nobody@x.com'))
        self.assertEqual(index.lookup('a@x.com'), '张三 <A@X.com>')

    def test_bloom_prefilter_is_enabled_for_large_sets(self):
        index = recipient_index.RecipientIndex(
            ['user%d@example.com' % i for i in range(5000)])
        stats = index.stats()
        self.assertTrue(stats['bloom_enabled'])
        self.assertGreater(stats['bit_count'], 0)
        self.assertLessEqual(stats['false_positive_rate'], 0.02)
        self.assertTrue(all(index.contains('user%d@example.com' % i)
                            for i in range(0, 5000, 97)))
        self.assertFalse(index.contains('missing@example.com'))

    def test_bloom_false_positive_never_drops_a_distinct_address(self):
        unique = ['user%d@example.com' % i for i in range(3000)]
        values = []
        for email in unique:
            values.extend([email, email.upper()])
        deduped, duplicates = recipient_index.dedupe_emails(values)
        self.assertEqual(len(deduped), 3000)
        self.assertEqual(len(duplicates), 3000)
        self.assertEqual([item.lower() for item in deduped],
                         [item.lower() for item in unique])

    def test_hundred_thousand_lookups_are_millisecond_scale(self):
        total = 100000
        emails = ['user%06d@factory.example.com' % i for i in range(total)]
        started = time.perf_counter()
        index = recipient_index.RecipientIndex(emails)
        build_seconds = time.perf_counter() - started
        self.assertEqual(len(index), total)
        sample = emails[::7]
        started = time.perf_counter()
        for email in sample:
            self.assertTrue(index.contains(email))
        for i in range(0, len(sample)):
            self.assertFalse(index.contains('absent%06d@factory.example.com' % i))
        elapsed = time.perf_counter() - started
        lookups = len(sample) * 2
        self.assertLess(build_seconds, 10.0)
        self.assertLess(elapsed / lookups, 0.001)
        stats = index.stats()
        self.assertLess(stats['bloom_bytes'], 2 * 1024 * 1024)


class ContactsRecipientIndexTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.mkdtemp(prefix='mail_sender_index_')
        self.path = os.path.join(self.tempdir, 'contacts.json')
        self.patch = mock.patch.object(contacts_store, 'CONTACTS_FILE', self.path)
        self.patch.start()
        contacts_store._reset_index_cache()

    def tearDown(self):
        contacts_store._reset_index_cache()
        self.patch.stop()
        shutil.rmtree(self.tempdir, ignore_errors=True)

    def _save(self, factories=None, address_book=None):
        data = contacts_store._empty()
        data['factories'] = factories or []
        data['address_book'] = address_book or []
        contacts_store.save(data)

    def test_recipient_index_covers_factories_cc_and_address_book(self):
        self._save(
            factories=[{
                'id': 'f1', 'name': 'J6-1', 'aliases': [],
                'recipients': ['张三 <a@x.com>', 'dup@x.com'],
                'cc': ['A@X.COM', 'cc@x.com'],
            }],
            address_book=[{'id': 'c1', 'name': '李四',
                           'email': 'person@x.com'}],
        )
        self.assertTrue(contacts_store.recipient_exists('a@x.com'))
        self.assertTrue(contacts_store.recipient_exists('dup@x.com'))
        self.assertTrue(contacts_store.recipient_exists('cc@x.com'))
        self.assertTrue(contacts_store.recipient_exists('PERSON@X.COM'))
        self.assertFalse(contacts_store.recipient_exists('nobody@x.com'))

    def test_dedupe_emails_uses_exact_index(self):
        deduped, duplicates = contacts_store.dedupe_emails(
            ['a@x.com', 'A@X.COM', 'b@x.com', 'a@x.com'])
        self.assertEqual(deduped, ['a@x.com', 'b@x.com'])
        self.assertEqual(duplicates, ['A@X.COM', 'a@x.com'])

    def test_index_cache_is_rebuilt_after_save(self):
        self._save(factories=[{
            'id': 'f1', 'name': 'J6-1', 'aliases': [],
            'recipients': ['old@x.com'], 'cc': [],
        }])
        self.assertTrue(contacts_store.recipient_exists('old@x.com'))
        self.assertFalse(contacts_store.recipient_exists('new@x.com'))
        self._save(factories=[{
            'id': 'f1', 'name': 'J6-1', 'aliases': [],
            'recipients': ['new@x.com'], 'cc': [],
        }])
        self.assertTrue(contacts_store.recipient_exists('new@x.com'))
        self.assertFalse(contacts_store.recipient_exists('old@x.com'))

    def test_normalize_entries_scales_with_large_duplicate_input(self):
        emails = ['user%d@x.com' % i for i in range(30000)]
        values = []
        for email in emails:
            values.extend([email, email.upper()])
        started = time.perf_counter()
        entries, invalid = contacts_store.normalize_entries('\n'.join(values))
        elapsed = time.perf_counter() - started
        self.assertEqual(invalid, [])
        self.assertEqual(len(entries), 30000)
        self.assertLess(elapsed, 5.0)


if __name__ == '__main__':
    unittest.main()
