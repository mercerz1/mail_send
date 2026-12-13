# -*- coding: utf-8 -*-
"""主 SMTP 失败后的路径二自动降级测试。"""
import unittest
from unittest import mock

import app


def _config(dry_run=False, enabled=True):
    return {
        'smtp_server': 'smtp.test.com',
        'smtp_port': 465,
        'smtp_ssl': True,
        'smtp_starttls': False,
        'smtp_user': '',
        'smtp_password': '',
        'from_addr': 'sender@test.com',
        'to_addrs': [],
        'semi_folder': '',
        'paths': {
            'path2': {
                'enabled': enabled,
                'dry_run': dry_run,
                'auto_fallback': True,
                'fallback_require_idle': True,
            },
        },
    }


def _draft():
    return {
        'factory': 'J6-1',
        'to_addrs': ['a@test.com'],
        'cc_addrs': [],
        'subject': '主题',
        'body': '正文',
        'body_html': '<p>正文</p>',
        'attachment': '',
        'attachments': [],
    }


def _auth_failure():
    return {
        'success': False,
        'status': 'failed',
        'delivered_count': 0,
        'message': 'SMTP 认证失败',
        'failed_recipients': [
            {'email': 'a@test.com', 'category': 'auth', 'message_cn': '认证失败'},
        ],
    }


class RecipientDisplayTests(unittest.TestCase):
    def _draft_with_entries(self):
        draft = _draft()
        draft['to_entries'] = ['张三 J6-1 <a@test.com>']
        draft['cc_entries'] = ['李四 J6-2 <cc@test.com>']
        draft['cc_addrs'] = ['cc@test.com']
        return draft

    def test_global_full_info_passes_entries_to_smtp(self):
        config = _config()
        config['fill_full_info'] = True
        success = {'success': True, 'status': 'success', 'delivered_count': 1,
                   'message': 'ok', 'failed_recipients': []}
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app.mailer, 'send_mail', return_value=success) as send, \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_ok'}):
            app.send_with_fallback(self._draft_with_entries())
        kwargs = send.call_args.kwargs
        self.assertEqual(kwargs.get('to_entries'), ['张三 J6-1 <a@test.com>'])
        self.assertEqual(kwargs.get('cc_entries'), ['李四 J6-2 <cc@test.com>'])

    def test_disabled_full_info_sends_bare_addresses_only(self):
        config = _config()
        config['fill_full_info'] = False
        success = {'success': True, 'status': 'success', 'delivered_count': 1,
                   'message': 'ok', 'failed_recipients': []}
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app.mailer, 'send_mail', return_value=success) as send, \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_ok'}):
            app.send_with_fallback(self._draft_with_entries())
        kwargs = send.call_args.kwargs
        self.assertIsNone(kwargs.get('to_entries'))
        self.assertIsNone(kwargs.get('cc_entries'))


class FoxmailSentSyncTests(unittest.TestCase):
    def test_smtp_success_appends_raw_message_and_hides_it_from_result(self):
        success = {
            'success': True, 'status': 'success', 'delivered_count': 1,
            'message': 'ok', 'failed_recipients': [],
            'raw_message': b'From: a@test.com\r\n\r\nbody',
        }
        sync_result = {'attempted': True, 'success': True,
                       'folder': 'Sent Messages', 'message': '已同步'}
        with mock.patch.object(app, 'CONFIG', _config()), \
                mock.patch.object(app.mailer, 'send_mail', return_value=success), \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_sync'}), \
                mock.patch.object(app.foxmail_sync, 'sync_sent',
                                  return_value=sync_result) as sync:
            result = app.send_with_fallback(_draft())
        sync.assert_called_once()
        self.assertEqual(sync.call_args.args[1], success['raw_message'])
        self.assertEqual(result['foxmail_sync'], sync_result)
        self.assertNotIn('raw_message', result)

    def test_sync_failure_does_not_turn_send_into_failure(self):
        success = {
            'success': True, 'status': 'success', 'delivered_count': 1,
            'message': 'ok', 'failed_recipients': [], 'raw_message': b'raw',
        }
        with mock.patch.object(app, 'CONFIG', _config()), \
                mock.patch.object(app.mailer, 'send_mail', return_value=success), \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_sync'}), \
                mock.patch.object(app.foxmail_sync, 'sync_sent',
                                  return_value={'attempted': True, 'success': False,
                                                'message': 'IMAP 不可用'}):
            result = app.send_with_fallback(_draft())
        self.assertTrue(result['success'])
        self.assertEqual(result['status'], 'success')
        self.assertFalse(result['foxmail_sync']['success'])


class RecipientValidationTests(unittest.TestCase):
    def _invalid(self, email='bad@ab93.com'):
        return {'valid': [], 'checked_domains': 1, 'invalid': [{
            'email': email, 'category': 'unknown_domain',
            'message_cn': '收件人邮箱所属域名不存在或无法解析，邮件无法送达',
            'code': 550, 'reason': 'DNS: domain not found',
        }]}

    def test_invalid_domain_blocks_smtp_and_names_recipient(self):
        config = _config()
        config['recipient_check'] = True
        draft = _draft()
        draft['to_addrs'] = ['bad@ab93.com']
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app.recipient_check, 'check_recipients',
                                  return_value=self._invalid()), \
                mock.patch.object(app.mailer, 'send_mail') as send, \
                mock.patch.object(app.path2_gui, 'run') as run:
            result = app.send_with_fallback(draft)
        send.assert_not_called()
        run.assert_not_called()
        self.assertFalse(result['success'])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['failed_recipients'][0]['email'], 'bad@ab93.com')
        self.assertIn('bad@ab93.com', result['message'])
        self.assertIn('域名不存在', result['message'])

    def test_recipient_check_error_does_not_block_send(self):
        config = _config()
        config['recipient_check'] = True
        success = {'success': True, 'status': 'success', 'delivered_count': 1,
                   'message': 'ok', 'failed_recipients': []}
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app.recipient_check, 'check_recipients',
                                  side_effect=RuntimeError('dns boom')), \
                mock.patch.object(app.mailer, 'send_mail',
                                  return_value=success) as send, \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_dns'}):
            result = app.send_with_fallback(_draft())
        send.assert_called_once()
        self.assertTrue(result['success'])

    def test_partial_invalid_with_fallback_success_still_reports_invalid(self):
        config = _config()
        config['recipient_check'] = True
        draft = _draft()
        draft['to_addrs'] = ['good@test.com', 'bad@ab93.com']
        check = {'valid': ['good@test.com'], 'checked_domains': 2,
                 'invalid': self._invalid()['invalid']}
        fallback_ok = {'success': True, 'message': '备用成功', 'log': []}
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app.recipient_check, 'check_recipients',
                                  return_value=check), \
                mock.patch.object(app.mailer, 'send_mail',
                                  return_value=_auth_failure()), \
                mock.patch.object(app.path2_gui, 'run',
                                  return_value=fallback_ok), \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_mix'}), \
                mock.patch.object(app, '_start_bounce_monitor'):
            result = app.send_with_fallback(draft)
        self.assertTrue(result['success'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['failed_recipients'][0]['email'], 'bad@ab93.com')
        self.assertIn('bad@ab93.com', result['message'])

    def test_partial_invalid_domain_sends_valid_recipients_only(self):
        config = _config()
        config['recipient_check'] = True
        draft = _draft()
        draft['to_addrs'] = ['good@test.com', 'bad@ab93.com']
        check = {'valid': ['good@test.com'], 'checked_domains': 2,
                 'invalid': self._invalid()['invalid']}
        success = {'success': True, 'status': 'success', 'delivered_count': 1,
                   'message': 'ok', 'failed_recipients': [],
                   'raw_message': b'raw'}
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app.recipient_check, 'check_recipients',
                                  return_value=check), \
                mock.patch.object(app.mailer, 'send_mail',
                                  return_value=success) as send, \
                mock.patch.object(app.foxmail_sync, 'sync_sent',
                                  return_value={'attempted': False}), \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_valid'}), \
                mock.patch.object(app, '_start_bounce_monitor'):
            result = app.send_with_fallback(draft)
        self.assertEqual(send.call_args.args[1], ['good@test.com'])
        self.assertTrue(result['success'])
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['failed_recipients'][0]['email'], 'bad@ab93.com')
        self.assertIn('bad@ab93.com', result['message'])


class AsyncBounceMonitorTests(unittest.TestCase):
    def _success(self):
        return {'success': True, 'status': 'success', 'delivered_count': 1,
                'message': 'ok', 'failed_recipients': [], 'raw_message': b'raw'}

    def test_bounce_monitor_runs_after_send_without_blocking_check(self):
        config = _config()
        config['bounce_check'] = True
        with mock.patch.object(app, 'CONFIG', config), \
                mock.patch.object(app.mailer, 'send_mail',
                                  return_value=self._success()), \
                mock.patch.object(app.bounce_check, 'check_bounces') as check, \
                mock.patch.object(app.foxmail_sync, 'sync_sent',
                                  return_value={'attempted': False}), \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_async'}), \
                mock.patch.object(app, '_start_bounce_monitor') as monitor:
            result = app.send_with_fallback(_draft())
        check.assert_not_called()
        monitor.assert_called_once()
        self.assertEqual(monitor.call_args.args[1], 's_async')
        self.assertEqual(result['status'], 'success')

    def test_bounce_check_disabled_does_not_start_monitor(self):
        with mock.patch.object(app, 'CONFIG', _config()), \
                mock.patch.object(app.mailer, 'send_mail',
                                  return_value=self._success()), \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_ok'}), \
                mock.patch.object(app, '_start_bounce_monitor') as monitor:
            result = app.send_with_fallback(_draft())
        monitor.assert_not_called()
        self.assertEqual(result['status'], 'success')


class SendFallbackTests(unittest.TestCase):
    def test_zero_delivery_auth_failure_uses_path2(self):
        with mock.patch.object(app, 'CONFIG', _config()), \
                mock.patch.object(app.mailer, 'send_mail', return_value=_auth_failure()), \
                mock.patch.object(app.path2_gui, 'run',
                                  return_value={'success': True, 'message': '备用成功',
                                                'log': []}) as run, \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_test'}) as mark_sent:
            result = app.send_with_fallback(_draft())
        self.assertTrue(result['success'])
        self.assertEqual(result['mode'], 'path2_fallback')
        self.assertEqual(result['sent_id'], 's_test')
        self.assertEqual(result['primary_error'], 'SMTP 认证失败')
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[0]['to_addrs'], ['a@test.com'])
        self.assertFalse(kwargs['force'])
        self.assertFalse(kwargs['dry_run'])
        self.assertEqual(mark_sent.call_args.args[7], 'path2_fallback')

    def test_partial_delivery_does_not_fallback(self):
        partial = {
            'success': True, 'status': 'partial', 'delivered_count': 1,
            'message': '部分成功',
            'failed_recipients': [
                {'email': 'b@test.com', 'category': 'mailbox_full'},
            ],
        }
        with mock.patch.object(app, 'CONFIG', _config()), \
                mock.patch.object(app.mailer, 'send_mail', return_value=partial), \
                mock.patch.object(app.path2_gui, 'run') as run, \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_partial'}):
            result = app.send_with_fallback(_draft())
        run.assert_not_called()
        self.assertEqual(result['status'], 'partial')
        self.assertTrue(result['success'])

    def test_path2_dry_run_blocks_fallback(self):
        with mock.patch.object(app, 'CONFIG', _config(dry_run=True)), \
                mock.patch.object(app.mailer, 'send_mail', return_value=_auth_failure()), \
                mock.patch.object(app.path2_gui, 'run') as run, \
                mock.patch.object(app.sent_store, 'mark_sent',
                                  return_value={'sent_id': 's_fail'}):
            result = app.send_with_fallback(_draft())
        run.assert_not_called()
        self.assertFalse(result['success'])
        self.assertIn('备用路径处于试运行', result['message'])


if __name__ == '__main__':
    unittest.main()
