# -*- coding: utf-8 -*-
"""发送前收件人域名校验。"""
import socket
import unittest

import recipient_check


def _nxdomain(domain):
    raise socket.gaierror(getattr(socket, 'EAI_NONAME', 11001),
                          'Name or service not known')


def _temporary(domain):
    raise socket.gaierror(getattr(socket, 'EAI_AGAIN', -3),
                          'Temporary failure in name resolution')


def _resolved(domain):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 0))]


class RecipientCheckTests(unittest.TestCase):
    def test_nonexistent_domain_is_invalid(self):
        result = recipient_check.check_recipients(
            ['invalid@example.invalid'], resolver=_nxdomain)
        self.assertEqual(len(result['invalid']), 1)
        item = result['invalid'][0]
        self.assertEqual(item['email'], 'invalid@example.invalid')
        self.assertEqual(item['category'], 'unknown_domain')
        self.assertIn('域名不存在', item['message_cn'])
        self.assertEqual(item['code'], 550)

    def test_resolved_domain_is_valid(self):
        result = recipient_check.check_recipients(
            ['ok@qq.com'], resolver=_resolved)
        self.assertEqual(result['invalid'], [])
        self.assertEqual(result['valid'], ['ok@qq.com'])

    def test_temporary_dns_failure_does_not_block_send(self):
        result = recipient_check.check_recipients(
            ['a@internal.corp'], resolver=_temporary)
        self.assertEqual(result['invalid'], [])
        self.assertEqual(result['valid'], ['a@internal.corp'])

    def test_domain_is_resolved_once_per_batch(self):
        calls = []

        def resolver(domain):
            calls.append(domain)
            return _resolved(domain)

        recipient_check.check_recipients(
            ['a@same.com', 'b@same.com', 'c@other.com'],
            resolver=resolver)
        self.assertEqual(sorted(calls), ['other.com', 'same.com'])

    def test_mixed_recipients_keep_valid_ones(self):
        def resolver(domain):
            if domain == 'ab93.com':
                return _nxdomain(domain)
            return _resolved(domain)

        result = recipient_check.check_recipients(
            ['bad@ab93.com', 'good@qq.com'], resolver=resolver)
        self.assertEqual([i['email'] for i in result['invalid']], ['bad@ab93.com'])
        self.assertEqual(result['valid'], ['good@qq.com'])

    def test_invalid_syntax_is_not_sent(self):
        result = recipient_check.check_recipients(
            ['not-an-email'], resolver=_resolved)
        self.assertEqual([i['email'] for i in result['invalid']], ['not-an-email'])
        self.assertEqual(result['valid'], [])


if __name__ == '__main__':
    unittest.main()
