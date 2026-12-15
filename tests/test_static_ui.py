# -*- coding: utf-8 -*-
"""主页面/管理页静态结构契约测试（黑夜模式、富文本编辑器、路径精简）。"""
import os
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX_HTML = os.path.join(BASE_DIR, 'static', 'index.html')
MANAGE_HTML = os.path.join(BASE_DIR, 'static', 'manage.html')
PATH2_HTML = os.path.join(BASE_DIR, 'static', 'path2.html')


def _read(path):
    with open(path, 'r', encoding='utf-8') as handle:
        return handle.read()


class MainPageLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read(INDEX_HTML)

    def test_file_card_has_organize_button_in_title_row(self):
        self.assertIn('class="card-title-row"', self.html)
        self.assertIn('onclick="organizeFiles()"', self.html)
        self.assertIn('/api/files/organize', self.html)
        self.assertIn('🗂 整理文件', self.html)

    def test_send_buttons_moved_before_factory_select(self):
        title = self.html.index('✉️ 编辑邮件（由服务器发送）')
        send = self.html.index('onclick="sendMail()"')
        select = self.html.index('id="factorySelect"')
        self.assertLess(title, send)
        self.assertLess(send, select)
        for marker in ('onclick="runSmtpPreflight()"', 'onclick="clearDraft()"'):
            self.assertGreater(self.html.index(marker), title)
            self.assertLess(self.html.index(marker), select)
        self.assertEqual(self.html.count('onclick="sendMail()"'), 1)
        self.assertEqual(self.html.count('onclick="runSmtpPreflight()"'), 1)
        self.assertEqual(self.html.count('onclick="clearDraft()"'), 1)

    def test_send_status_notice_sits_directly_under_editor_title(self):
        title = self.html.index('✉️ 编辑邮件（由服务器发送）')
        status = self.html.index('id="statusMessage"')
        factory_select = self.html.index('id="factorySelect"')
        self.assertEqual(self.html.count('id="statusMessage"'), 1)
        self.assertLess(title, status)
        self.assertLess(status, factory_select)

    def test_organize_clears_attachment_and_refreshes_files(self):
        start = self.html.index('async function organizeFiles()')
        end = self.html.index('async function', start + 10)
        source = self.html[start:end]
        self.assertIn("currentAttachment = ''", source)
        self.assertIn('loadFiles()', source)
        self.assertIn('confirm(', source)


class IndexStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read(INDEX_HTML)

    def test_dark_theme_and_toggle(self):
        self.assertIn('data-theme="dark"', self.html)
        self.assertIn('id="themeToggle"', self.html)

    def test_rich_editor_with_toolbar(self):
        self.assertIn('id="mailBodyEditor"', self.html)
        self.assertIn('contenteditable="true"', self.html)
        self.assertIn('id="editorToolbar"', self.html)

    def test_no_body_template_checkbox(self):
        self.assertIn('id="cfg-no-body-template"', self.html)

    def test_path3_removed(self):
        self.assertNotIn('data-tab="path3"', self.html)
        self.assertNotIn('id="panel-path3"', self.html)
        self.assertNotIn('/api/path3/', self.html)

    def test_main_page_has_full_info_option(self):
        self.assertIn('id="cfg-fill-full-info"', self.html)
        self.assertIn("fill_full_info: checked('cfg-fill-full-info')", self.html)
        self.assertIn("c.fill_full_info !== false", self.html)

    def test_path1_restored_send_and_trigger_actions(self):
        for marker in ('path1SmtpSend', 'path1Deliver', 'path1Trigger',
                       'id="p1-delivery"', 'id="p1-exe"', 'id="p1-outbox"',
                       'id="p1-key"'):
            self.assertIn(marker, self.html)
        for endpoint in ('/api/path1/deliver', '/api/path1/trigger'):
            self.assertIn(endpoint, self.html)

    def test_main_page_has_foxmail_sent_sync_option(self):
        for marker in ('id="cfg-foxmail-sync"', 'id="cfg-imap-host"',
                       'id="cfg-imap-port"', 'id="cfg-imap-folder"',
                       'foxmail_sync:', 'foxmail_imap_host:',
                       '同步到 Foxmail 已发送'):
            self.assertIn(marker, self.html)

    def test_file_list_shows_detected_file_type(self):
        self.assertIn('f.file_type_label', self.html)
        self.assertIn("f.file_type === 'ipqc'", self.html)

    def test_send_result_reports_foxmail_sync(self):
        self.assertIn('data.foxmail_sync', self.html)
        self.assertIn('已同步到 Foxmail 已发送', self.html)

    def test_recipient_preview_passes_attachment_for_type_routing(self):
        self.assertIn("'&file=' + encodeURIComponent(file)", self.html)
        self.assertIn('data.type_routed', self.html)
        self.assertIn('按文件类型改用名单', self.html)

    def test_index_no_longer_hosts_path2_modules(self):
        for marker in ('id="panel-path2"', 'data-tab="path2"', 'path2Run(',
                       '/api/path2/run', 'loadPathsStatus('):
            self.assertNotIn(marker, self.html)
        self.assertIn('href="/path2"', self.html)


class IndexScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read(INDEX_HTML)

    def test_get_draft_returns_html(self):
        self.assertIn("body_html: document.getElementById('mailBodyEditor').innerHTML", self.html)

    def test_no_filename_template_substitution(self):
        self.assertNotIn("template.split('{filename}').join(name)", self.html)

    def test_disable_body_template_supported(self):
        self.assertIn('disable_body_template', self.html)

    def test_send_mail_refreshes_file_list_after_success(self):
        start = self.html.index('async function sendMail()')
        end = self.html.index('function suggestEncryption', start)
        source = self.html[start:end]
        self.assertIn('loadFiles()', source)
        self.assertGreater(source.index('loadFiles()'),
                           source.index("showStatus(text, 'success')"))

    def test_load_draft_strips_filename_placeholder(self):
        start = self.html.index('async function loadDraft(')
        end = self.html.index('function renderAttachment', start)
        source = self.html[start:end]
        self.assertIn("replace(/\\{filename\\}/g, '')", source)

    def test_template_rich_editor_and_toolbar(self):
        self.assertIn('id="templateEditor"', self.html)
        self.assertIn('id="templateToolbar"', self.html)
        self.assertNotIn('<textarea id="cfg-body-template"', self.html)
        start = self.html.index('id="templateToolbar"')
        end = self.html.index('id="templateEditor"', start)
        toolbar = self.html[start:end]
        self.assertIn('templateCmd(', toolbar)
        self.assertIn('templateLink()', toolbar)

    def test_config_template_uses_rich_editor_html(self):
        load_start = self.html.index('async function loadConfigUI')
        load_end = self.html.index('function refreshFactoryOptions', load_start)
        self.assertIn('setTemplateFromConfig(c.body_template)',
                      self.html[load_start:load_end])
        save_start = self.html.index('async function saveConfig')
        save_end = self.html.index('async function testSmtpLogin', save_start)
        self.assertIn('templateEditorHtml()',
                      self.html[save_start:save_end])

    def test_load_draft_applies_rich_template_to_body(self):
        start = self.html.index('async function loadDraft(')
        end = self.html.index('function renderAttachment', start)
        source = self.html[start:end]
        self.assertIn('editor.innerHTML = templateHtml', source)

    def test_already_sent_filter_and_toggle(self):
        self.assertIn('already_sent', self.html)
        self.assertIn('id="showSentFiles"', self.html)

    def test_send_result_reports_fallback_and_failures(self):
        self.assertIn('path2_fallback', self.html)
        self.assertIn('primary_error', self.html)
        self.assertIn('failed_recipients', self.html)

    def test_path2_page_uses_body_html(self):
        self.assertIn('payload.body_html =', _read(PATH2_HTML))

    def test_theme_persistence_and_system_preference(self):
        self.assertIn("localStorage.setItem('mail-theme'", self.html)
        self.assertIn("prefers-color-scheme: dark", self.html)

    def test_editor_commands_use_exec_command(self):
        self.assertIn('document.execCommand', self.html)
        for command in ('fontName', 'fontSize', 'bold', 'italic', 'underline',
                        'strikeThrough', 'foreColor', 'justifyLeft',
                        'insertUnorderedList', 'createLink', 'removeFormat'):
            self.assertIn(command, self.html)

    def test_path1_direct_send_uses_smtp_send_mail(self):
        start = self.html.index('async function path1SmtpSend')
        end = self.html.index('async function path1Deliver', start)
        source = self.html[start:end]
        self.assertIn('await sendMail()', source)

    def test_eml_list_has_deliver_action(self):
        start = self.html.index('function renderEmlList')
        end = self.html.index('async function loadEmlList', start)
        self.assertIn('path1Deliver(', self.html[start:end])

    def test_send_success_polls_async_bounce_status(self):
        self.assertIn('pollBounceStatus(data.sent_id)', self.html)
        self.assertIn('/api/sent/status?sent_id=', self.html)
        self.assertIn('收到退信', self.html)


class Path2PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read(PATH2_HTML)

    def test_path2_page_controls_and_actions(self):
        for marker in ('id="p2-idle"', 'id="p2-dry"', 'id="p2-title"',
                       'id="p2-engine"', 'id="p2-send-key"',
                       'id="p2-fill-full-info"', 'path2Run(',
                       'path2Windows(', 'path2Controls(',
                       'runPreflight('):
            self.assertIn(marker, self.html)
        for endpoint in ('/api/path2/run', '/api/path2/windows',
                         '/api/path2/controls', '/api/paths/preflight'):
            self.assertIn(endpoint, self.html)

    def test_path2_page_has_draft_inputs(self):
        for marker in ('id="p2-factory"', 'id="p2-attachment"',
                       'id="p2-subject"', 'id="p2-body"'):
            self.assertIn(marker, self.html)

    def test_path2_page_only_loads_status_on_demand(self):
        self.assertIn("loadStatus()", self.html)
        self.assertNotIn('setInterval', self.html)

    def test_path2_full_info_follows_global_setting(self):
        self.assertIn("fill_full_info: checked('p2-fill-full-info')", self.html)
        self.assertIn('data.fill_full_info', self.html)
        self.assertIn('与主页「填入完整信息」设置同步', self.html)

    def test_path2_recipient_preview_follows_attachment_type(self):
        self.assertIn("'&file=' + encodeURIComponent(file)", self.html)
        self.assertIn("attachmentSelect.addEventListener('change', refreshRecipientsPreview)", self.html)
        self.assertIn('data.type_routed', self.html)


class ManagePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read(MANAGE_HTML)

    def test_recipient_card_ids(self):
        for marker in ('id="factoryToCards"', 'id="factoryCcCards"',
                       'id="recipientQuickAdd"', 'id="factoryAliases"'):
            self.assertIn(marker, self.html)

    def test_recipient_card_functions(self):
        for name in ('renderRecipientCards(', 'addRecipientCard(',
                     'editRecipientCard(', 'deleteRecipientCard('):
            self.assertIn(name, self.html)
        self.assertIn('event.stopPropagation()', self.html)

    def test_import_entries(self):
        for marker in ('id="importFactorySelect"', 'id="importFactoryBtn"',
                       'id="contactImportText"', 'id="contactImportBtn"'):
            self.assertIn(marker, self.html)
        self.assertIn('importGlobal()', self.html)

    def test_people_row_click_edits(self):
        self.assertIn('<tr onclick="editPerson(', self.html)

    def test_split_emails_extracts_display_name_angle_address(self):
        start = self.html.index('function parseEmailEntries(text)')
        end = self.html.index('function splitAliases', start)
        source = self.html[start:end]
        self.assertIn('/<([^<>]*)>/', source)

    def test_factory_save_keeps_full_recipient_entries(self):
        start = self.html.index('async function saveFactory()')
        end = self.html.index('async function deleteFactory', start)
        source = self.html[start:end]
        self.assertIn('toCheck.entries', source)
        self.assertIn('ccCheck.entries', source)

    def test_factory_nested_matching_config(self):
        for marker in ('id="factoryNested"', "'主要格式':'嵌套格式1';'嵌套格式2'",
                       'nested_rules', 'nested: document.getElementById'):
            self.assertIn(marker, self.html)

    def test_factory_form_explains_ipqc_companion_list(self):
        self.assertIn('厂区名+IPQC', self.html)
        self.assertIn('J6-1IPQC', self.html)

    def test_recipient_cards_preserve_full_entries(self):
        start = self.html.index('function renderRecipientCards()')
        end = self.html.index('function addRecipientCard', start)
        source = self.html[start:end]
        self.assertIn('recipientEntries', source)
        self.assertIn('esc(entry)', source)

    def test_recipient_cards_scroll_inside_bounded_area(self):
        start = self.html.index('.recipient-cards {')
        end = self.html.index('}', start)
        rule = self.html[start:end]
        self.assertIn('max-height:', rule)
        self.assertIn('overflow-y: auto', rule)

    def test_factory_list_fills_column_instead_of_leaving_blank_area(self):
        self.assertIn('class="card factory-list-card"', self.html)
        self.assertIn('.factory-list-card', self.html)
        start = self.html.index('.factory-list-card {')
        end = self.html.index('}', start)
        rule = self.html[start:end]
        self.assertIn('display: flex', rule)
        self.assertIn('flex-direction: column', rule)
        self.assertIn('min-height: 0', rule)
        list_start = self.html.index('.factory-list-card .list {')
        list_end = self.html.index('}', list_start)
        list_rule = self.html[list_start:list_end]
        self.assertIn('flex:', list_rule)
        self.assertIn('min-height: 0', list_rule)
        self.assertIn('overflow', list_rule)

    def test_factory_cards_support_drag_reorder(self):
        self.assertIn('draggable="true"', self.html)
        self.assertIn('data-factory-id=', self.html)
        for name in ('factoryDragStart(', 'factoryDragOver(',
                     'factoryDrop(', 'factoryDragEnd('):
            self.assertIn(name, self.html)
        self.assertIn('/api/contacts/factories/reorder', self.html)
        self.assertIn('drag-handle', self.html)

    def test_reorder_persists_dom_order(self):
        start = self.html.index('async function factoryDrop(')
        end = self.html.index('function factoryDragEnd', start)
        source = self.html[start:end]
        self.assertIn("querySelectorAll('.list-item')", source)
        self.assertIn("api('/api/contacts/factories/reorder'", source)
        self.assertIn('ids: ids', source)


class ManageSentPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read(MANAGE_HTML)

    def test_resend_controls(self):
        self.assertIn('resendSentRecord', self.html)
        self.assertIn('/api/sent/resend', self.html)
        self.assertIn('allow_changed', self.html)
        self.assertIn('resend_target', self.html)

    def test_failed_recipients_displayed(self):
        self.assertIn('failed_recipients', self.html)

    def test_manage_dark_theme(self):
        self.assertIn('data-theme="dark"', self.html)
        self.assertIn('id="themeToggle"', self.html)
        self.assertIn("localStorage.setItem('mail-theme'", self.html)


if __name__ == '__main__':
    unittest.main()
