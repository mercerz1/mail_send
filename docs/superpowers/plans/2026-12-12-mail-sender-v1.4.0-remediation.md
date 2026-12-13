# 邮件发送工具 v1.4.0 整改 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有 Flask + 原生前端架构内完成 12 项整改：收敛发送链路、修复收件人/厂区导入与匹配、增强正文与页面交互、增加已发送去重/重发、失败原因标准化和黑夜模式。

**Architecture:** 数据层集中在 `contacts_store.py`，新增 `sent_store.py` 管理文件指纹；发送层由 `mailer.py` 负责 SMTP/HTML/失败分类，`path2_gui.py` 负责 Foxmail 备用路径；`app.py` 提供 SMTP 主路径、自动降级和新增 API；两个静态页使用同一套 CSS 变量主题。

**Tech Stack:** Python 3.13、Flask、smtplib/email、pywinauto（仅路径二）、原生 HTML/CSS/JS、unittest、PyInstaller。

**Spec:** `docs/superpowers/specs/2026-12-12-mail-sender-remediation-design.md`

## Global Constraints

- 版本号统一升级为 `1.4.0`。
- 不引入新的 Python 或前端依赖。
- 不改变 SMTP 密码约束：不打印、不记录、不写入记忆；页面继续使用 `******` 掩码；审计日志只记录 `smtp_password(已隐藏)`。
- 路径三必须从源码、路由、配置和页面中移除；`path3_smtp.py` 移入 `backup/`，不参与构建。
- 路径一仅保留 EML 生成/校验/打开，不作为发送路径。
- 自动降级只在 SMTP 零送达且属于整体性错误时触发；部分送达不降级。
- 项目当前不是 git 仓库，任务末尾的“检查点”用文件备份和测试结果代替 `git commit`。
- 测试命令统一在项目根目录执行，Python 使用 `D:\ruanjian\python\python.exe`。
- 不覆盖 F 盘部署，除非用户明确要求。

## Review Focus

- 含多个 `<>`、中英文分隔符、重复地址的收件人文本：必须全部提取、去重，错误项单独报告。测试在 Task 1。
- `J6-1` 与 `J6-10研发线` 等重叠厂区编码：必须按完整名称/编码边界优先，不能误发到错误厂区。测试在 Task 3。
- 部分收件人成功、部分邮箱已满：必须返回部分成功明细，不能触发 Foxmail 降级导致重复发送。测试在 Task 5、Task 8。
- 重发时同名文件内容已变化：必须要求二次确认，不能静默发送不同文件。测试在 Task 9。
- 路径二正文 HTML 剪贴板失败：必须退回纯文本并保留可诊断错误。测试在 Task 7。
- 黑夜模式下表格、输入框、富文本编辑器、状态提示：文字与背景必须保持可读。静态断言在 Task 10/13，视觉检查在 Task 14。

---

### Task 1: 收件人与通讯录文本解析

**Files:**
- Modify: `contacts_store.py`
- Test: `tests/test_contacts_parsing.py`

**Interfaces:**
- Consumes: 现有 `EMAIL_RE`、`SEPARATOR_RE`。
- Produces:
  - `extract_emails(value) -> list[str]`：提取有效地址，优先 `<...>`。
  - `normalize_emails(value) -> tuple[list[str], list[str]]`：返回 `(valid, invalid)`，大小写不敏感去重。
  - `parse_contact_lines(text, default_factory='') -> tuple[list[dict], list[str]]`：联系人字典键为 `name/email/factory/department/role/note`，无效行为原始文本列表。
  - `import_contacts(text, default_factory='') -> dict`：返回 `success/message/added/updated/skipped/invalid`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_contacts_parsing.py` 写入：

```python
import unittest
from unittest import mock
import contacts_store

class RecipientParsingTests(unittest.TestCase):
    def test_angle_address_is_extracted(self):
        valid, invalid = contacts_store.normalize_emails('张三<zhangsan@x.com>')
        self.assertEqual(valid, ['zhangsan@x.com'])
        self.assertEqual(invalid, [])

    def test_chinese_factory_prefix_and_duplicates(self):
        valid, invalid = contacts_store.normalize_emails(
            '张三 J6-1 <a@x.com>, b@x.com; A@X.COM')
        self.assertEqual(valid, ['a@x.com', 'b@x.com'])
        self.assertEqual(invalid, [])

    def test_contact_lines_split_name_factory_email(self):
        contacts, invalid = contacts_store.parse_contact_lines(
            '张三 J6-1 <a@x.com>\n李四 <b@x.com>')
        self.assertEqual(contacts[0]['name'], '张三')
        self.assertEqual(contacts[0]['factory'], 'J6-1')
        self.assertEqual(contacts[0]['email'], 'a@x.com')
        self.assertEqual(contacts[1]['name'], '李四')
        self.assertEqual(contacts[1]['factory'], '')
        self.assertEqual(invalid, [])

    def test_import_contacts_deduplicates_by_email(self):
        with mock.patch.object(contacts_store, 'load',
                               return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save', side_effect=lambda d: d):
            result = contacts_store.import_contacts(
                '张三 J6-1 <a@x.com>\n张三 J6-1 <A@X.COM>\n李四 <b@x.com>')
        self.assertEqual(result['added'], 2)
        self.assertEqual(result['skipped'], 1)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_contacts_parsing.py" -v`
Expected: FAIL，`normalize_emails` 未提取尖括号地址或 `parse_contact_lines` 不存在。

- [ ] **Step 3: 实现解析器**

在 `contacts_store.py` 中实现：
- 先按行处理；每行用 `<([^<>]+)>` 提取尖括号地址并记录已消费区间。
- 剩余文本按 `SEPARATOR_RE` 切分，裸地址逐项校验。
- 无效项保留原文本，去重后返回。
- `parse_contact_lines` 对每行取第一个地址；地址前文本按空白/逗号切分：第一段为姓名，其余为厂别；厂别可用 `match_factory` 归一化。
- 支持 `姓名,厂别,邮箱` 三列格式。

- [ ] **Step 4: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_contacts_parsing.py" -v`
Expected: PASS（3 项）。

- [ ] **Step 5: 检查点**

备份 `contacts_store.py` 为 `backup/contacts_store.py.task1.bak`，记录测试通过。不要执行 git commit（当前非 git 仓库）。

---

### Task 2: 厂区名单归一化、通讯录导入与全局收件人解析

**Files:**
- Modify: `contacts_store.py`
- Modify: `app.py`（`normalize_smtp`）
- Test: `tests/test_factory_lists.py`

**Interfaces:**
- Consumes: Task 1 的 `normalize_emails`、`parse_contact_lines`。
- Produces:
  - `import_factory_contacts(factory_ref) -> dict`：从厂区收件人/抄送导入通讯录，返回 `added/updated/skipped`。
  - `_normalize(data)`：工厂 `recipients/cc` 解析去重，`cc` 不与 `recipients` 重复。
  - `resolve_lists`：`to` 自身去重，`cc` 与 `to` 去重。
  - `normalize_smtp(config)`：`to_addrs` 通过 `normalize_emails` 清洗。

- [ ] **Step 1: 写失败测试**

在 `tests/test_factory_lists.py` 写入：

```python
import unittest
from unittest import mock
import contacts_store

class FactoryListTests(unittest.TestCase):
    def test_factory_save_deduplicates_and_removes_cc_overlap(self):
        with mock.patch.object(contacts_store, 'load', return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save', side_effect=lambda d: d):
            result = contacts_store.upsert_factory({
                'name': 'J6-1',
                'recipients': ['A@x.com', 'a@x.com', 'b@x.com'],
                'cc': ['B@X.COM', 'c@x.com'],
            })
        self.assertTrue(result['success'])
        self.assertEqual(result['factory']['recipients'], ['A@x.com', 'b@x.com'])
        self.assertEqual(result['factory']['cc'], ['c@x.com'])

    def test_import_factory_contacts_roles(self):
        factory = {'id': 'f1', 'name': 'J6-1',
                   'recipients': ['a@x.com'], 'cc': ['b@x.com', 'a@x.com']}
        with mock.patch.object(contacts_store, 'list_factories', return_value=[factory]), \
             mock.patch.object(contacts_store, 'load',
                               return_value=contacts_store._empty()), \
             mock.patch.object(contacts_store, 'save', side_effect=lambda d: d):
            result = contacts_store.import_factory_contacts('J6-1')
        self.assertEqual(result['added'], 2)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_factory_lists.py" -v`
Expected: FAIL，`import_factory_contacts` 不存在或去重结果不符。

- [ ] **Step 3: 实现导入与归一化**

- 在 `_normalize` 中调用 `normalize_emails`，并剔除 `cc` 与 `recipients` 重复项。
- `upsert_factory` 保存前复用同一逻辑。
- 新增 `import_factory_contacts`：收件人角色「收件人」，抄送角色「抄送」；同一邮箱同时出现时保留「收件人」。
- `import_global` 内部改用 `normalize_emails`。
- `normalize_smtp` 调用 `normalize_emails(config.get('to_addrs'))`，仅保留有效地址。

- [ ] **Step 4: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_factory_lists.py" -v`
Expected: PASS（2 项）。

- [ ] **Step 5: 检查点**

备份 `contacts_store.py`、`app.py`；确认 Task 1 测试仍通过。

---

### Task 3: 厂区别名与 IPQC 文件名匹配

**Files:**
- Modify: `contacts_store.py`
- Test: `tests/test_factory_matching.py`

**Interfaces:**
- Consumes: `list_factories()`。
- Produces:
  - 工厂记录新增可选 `aliases: list[str]`。
  - `match_factory(text) -> str`：返回厂区正式名称。
  - 内部 `_factory_match_candidates(factory) -> list[tuple[str, int, str]]`，元素为 `(候选, 类别分, 候选类型)`。

- [ ] **Step 1: 写失败测试**

```python
import unittest
from unittest import mock
import contacts_store

class FactoryMatchingTests(unittest.TestCase):
    def test_ipqc_filename_matches_code_prefix(self):
        factories = [{'name': 'J6-1研发线', 'aliases': [], 'recipients': [], 'cc': []}]
        with mock.patch.object(contacts_store, 'list_factories', return_value=factories):
            self.assertEqual(
                contacts_store.match_factory(
                    'J6-1加硬硝酸钾测试结果20261212-IPQC10点30分送样.xlsx'),
                'J6-1研发线')

    def test_longer_code_wins(self):
        factories = [
            {'name': 'J6-1', 'aliases': [], 'recipients': [], 'cc': []},
            {'name': 'J6-10研发线', 'aliases': [], 'recipients': [], 'cc': []},
        ]
        with mock.patch.object(contacts_store, 'list_factories', return_value=factories):
            self.assertEqual(contacts_store.match_factory('J6-10测试结果.xlsx'),
                             'J6-10研发线')

    def test_alias_matches(self):
        factories = [{'name': 'J6-1研发线', 'aliases': ['一线'], 'recipients': [], 'cc': []}]
        with mock.patch.object(contacts_store, 'list_factories', return_value=factories):
            self.assertEqual(contacts_store.match_factory('一线IPQC结果.xlsx'), 'J6-1研发线')
```

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_factory_matching.py" -v`
Expected: FAIL，IPQC 文件名或长编码匹配错误。

- [ ] **Step 3: 实现分级匹配**

- 候选类别分：完整名称 4000、别名 3000、编码 2000、去后缀 1000；同类别按候选长度降序。
- 编码候选用 `[A-Za-z0-9._-]+` 前缀提取，并用前后非字母数字边界匹配，避免 `J6-1` 命中 `J6-10`。
- 文本和候选统一 `upper()` 并去除空格、全角标点。
- `aliases` 支持列表或逗号分隔字符串，`_normalize` 统一为去重列表。

- [ ] **Step 4: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_factory_matching.py" -v`
Expected: PASS（3 项）。

- [ ] **Step 5: 检查点**

备份 `contacts_store.py`；确认 Task 1/2 测试仍通过。

---

### Task 4: 已发送文件指纹存储

**Files:**
- Create: `sent_store.py`
- Test: `tests/test_sent_store.py`

**Interfaces:**
- Produces:
  - `SENT_FILE`：`data/sent_files.json` 路径。
  - `fingerprint_file(path) -> str`：返回 `sha256:<hex>`；失败返回 `''`。
  - `mark_sent(file_path, factory, to_addrs, cc_addrs, subject, body, body_html, mode, status='success', message='', failures=None) -> dict`。
  - `is_sent(fingerprint) -> bool`：仅 `status == 'success'` 返回 True。
  - `find(sent_id) -> dict | None`。
  - `list_records(limit=200) -> list[dict]`：新→旧。
  - 记录字段：`sent_id/fingerprint/file_name/file_size/factory/to/cc/subject/body/body_html/mode/status/sent_at/message/failures`。

- [ ] **Step 1: 写失败测试**

```python
import os
import tempfile
import unittest
from unittest import mock
import sent_store

class SentStoreTests(unittest.TestCase):
    def test_fingerprint_and_success_marking(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'a.xlsx')
            with open(path, 'wb') as f:
                f.write(b'hello')
            with mock.patch.object(sent_store, 'SENT_FILE', os.path.join(tmp, 'sent.json')):
                fp = sent_store.fingerprint_file(path)
                self.assertTrue(fp.startswith('sha256:'))
                record = sent_store.mark_sent(path, 'J6-1', ['a@x.com'], [], '主题',
                                              '正文', '<p>正文</p>', 'smtp')
                self.assertTrue(sent_store.is_sent(fp))
                self.assertEqual(sent_store.find(record['sent_id'])['file_name'], 'a.xlsx')

    def test_partial_is_not_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'a.xlsx')
            with open(path, 'wb') as f:
                f.write(b'hello')
            with mock.patch.object(sent_store, 'SENT_FILE', os.path.join(tmp, 'sent.json')):
                fp = sent_store.fingerprint_file(path)
                sent_store.mark_sent(path, 'J6-1', ['a@x.com'], [], '主题',
                                     '正文', '', 'smtp', status='partial')
                self.assertFalse(sent_store.is_sent(fp))
```

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_sent_store.py" -v`
Expected: FAIL，模块不存在。

- [ ] **Step 3: 实现 `sent_store.py`**

- 使用 `_LOCK`、原子写入 `temp + os.replace`。
- 文件不存在时返回空结构 `{'version': 1, 'records': []}`。
- `fingerprint_file` 按 64KB 分块读取，缓存键为 `(abspath, size, mtime_ns)`。
- `mark_sent` 生成 `s_` + uuid，追加记录并保留最近 5000 条。
- 不记录任何密码字段。

- [ ] **Step 4: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_sent_store.py" -v`
Expected: PASS（2 项）。

- [ ] **Step 5: 检查点**

备份新文件；确认 `data/sent_files.json` 未在测试外产生。

---

### Task 5: SMTP HTML 邮件、部分失败与中文原因

**Files:**
- Modify: `mailer.py`
- Test: `tests/test_mailer_failures.py`
- Test: `tests/test_rich_body.py`

**Interfaces:**
- Consumes: 现有 `smtp_config`、`friendly_error`。
- Produces:
  - `classify_recipient_failure(code, reason='') -> dict`，键为 `category/message_cn/code/reason`。
  - `send_mail(smtp_cfg, to_addrs, subject, body, attachment_paths=None, cc_addrs=None, body_html=None) -> dict`。
  - 返回新增：`status`（`success/partial/failed`）、`delivered_count`、`failed_recipients`。
  - MIME 结构：`multipart/mixed` 外层，内层 `multipart/alternative` 含 plain + html。

- [ ] **Step 1: 写失败测试**

在 `tests/test_mailer_failures.py` 写入：

```python
import unittest
import mailer

class FailureClassificationTests(unittest.TestCase):
    def test_mailbox_full(self):
        result = mailer.classify_recipient_failure(552, 'mailbox full')
        self.assertEqual(result['category'], 'mailbox_full')
        self.assertIn('邮箱已满', result['message_cn'])

    def test_unknown_user(self):
        result = mailer.classify_recipient_failure(550, '5.1.1 user unknown')
        self.assertEqual(result['category'], 'unknown_user')

    def test_sender_mismatch(self):
        result = mailer.classify_recipient_failure(553, 'mail from must equal authorized user')
        self.assertEqual(result['category'], 'sender')
```

在 `tests/test_rich_body.py` 写入 MIME 结构测试：mock `smtplib.SMTP_SSL` 捕获 `sendmail` 的 message 字符串，断言同时包含 `text/plain` 与 `text/html`。

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_mailer_failures.py" -v`
Expected: FAIL，`classify_recipient_failure` 不存在。

- [ ] **Step 3: 实现失败分类与返回结构**

- 映射 `452/552`、`mailbox full/quota` → `mailbox_full`。
- `550 5.1.1/user unknown` → `unknown_user`；`550 5.7.1/relay denied` → `relay_denied`。
- `554/spam` → `spam`；`450/451/421` → `temporary`；`530/535` → `auth`；`553` → `sender`。
- `sendmail` 返回的 refused 字典逐项转换；捕获 `SMTPRecipientsRefused`。
- 全部拒绝时 `status='failed'`；部分拒绝 `status='partial'`；全部接受 `status='success'`。
- 保留 `success` 字段：`delivered_count > 0` 为 True。

- [ ] **Step 4: 实现 HTML MIME**

- 外层 `MIMEMultipart('mixed')`。
- 内层 `MIMEMultipart('alternative')`，先 `MIMEText(body,'plain','utf-8')`，有 `body_html` 时再加 `MIMEText(body_html,'html','utf-8')`。
- 附件继续挂在外层。
- 不改变 `From/To/Cc/Subject` 生成逻辑。

- [ ] **Step 5: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_mailer_failures.py" -v`
Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_rich_body.py" -v`
Expected: PASS。

- [ ] **Step 6: 检查点**

备份 `mailer.py`。

---

### Task 6: 路径一 EML 增加 HTML alternative

**Files:**
- Modify: `path1_eml.py`
- Test: `tests/test_rich_body.py`

**Interfaces:**
- Consumes: Task 5 的 HTML 概念。
- Produces: `build_eml(subject, body, attachment_paths, eml_dir, from_addr, to_addrs, cc_addrs=None, body_html=None)`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_rich_body.py` 增加：调用 `build_eml` 传入 `body_html='<p><u>正文</u></p>'`，用 `BytesParser` 回读，断言存在 `text/html` 部件且包含 `<u>正文</u>`。

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_rich_body.py" -v`
Expected: FAIL，`build_eml` 不接受 `body_html` 或没有 HTML 部件。

- [ ] **Step 3: 实现 HTML alternative**

- 先 `msg.set_content(body or '', subtype='plain', charset='utf-8')`。
- 有 `body_html` 时 `msg.add_alternative(body_html, subtype='html', charset='utf-8')`。
- 再添加附件，保持现有文件名与 MIME 逻辑。
- `app.api_path1_prepare` 调用时传入 `draft.get('body_html')`。

- [ ] **Step 4: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_rich_body.py" -v`
Expected: PASS。

- [ ] **Step 5: 检查点**

备份 `path1_eml.py`。

---

### Task 7: Windows HTML 剪贴板与路径二富文本正文

**Files:**
- Modify: `win_utils.py`
- Modify: `path2_gui.py`
- Test: `tests/test_rich_body.py`

**Interfaces:**
- Consumes: Task 5 的 `body_html`。
- Produces:
  - `win_utils._build_cf_html(html, plain_text='') -> bytes`：生成带正确字节偏移的 CF_HTML 负载。
  - `win_utils.set_clipboard_html(html, plain_text='') -> bool`：写入 `HTML Format` 与 `CF_UNICODETEXT`。
  - `path2_gui._paste_html(html, plain_text, expected_hwnd=None) -> bool`。
  - `_fill_body_compose(compose_hwnd, window, body, cfg, log, body_html=None)`。
  - `_uia_fill_compose(compose_hwnd, draft, log, cfg=None)` 读取 `draft['body_html']`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_rich_body.py` 增加：
- 构造 `win_utils._build_cf_html('<p>正文</p>', '正文')`，断言 `StartHTML/EndHTML/StartFragment/EndFragment` 偏移指向正确字节位置。
- mock `_find_body_target` 返回控件、mock `_paste_html`，调用 `_fill_body_compose(..., body_html='<p>正文</p>')`，断言 `_paste_html` 收到 HTML 参数。
- mock `set_clipboard_html` 返回 False，断言路径二退回 `_paste_text` 或返回明确错误。

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_rich_body.py" -v`
Expected: FAIL，`_build_cf_html`/`set_clipboard_html` 不存在。

- [ ] **Step 3: 实现 CF_HTML**

- 注册 `HTML Format`；构造头部时先写固定模板，再按 UTF-8 字节计算四个偏移。
- `StartFragment` 指向 `<!--StartFragment-->` 后一字节，`EndFragment` 指向 `<!--EndFragment-->` 前一字节。
- 同时写入纯文本，便于不支持 HTML 的控件。
- 所有内存用 `GlobalAlloc(GMEM_MOVEABLE)`，失败返回 False。

- [ ] **Step 4: 路径二接入 HTML**

- `_paste_html` 调 `set_clipboard_html`，再 `send_hotkey_if_foreground(hwnd,'ctrl+v')`。
- `_fill_body_compose` 新增 `body_html` 参数；有 HTML 时优先 `_paste_html`，失败退回 `_paste_text`。
- `_uia_fill_compose` 与 `_run_impl` 的键盘路径都把 `draft.get('body_html')` 传入。
- 日志记录「已填写富文本正文」或「HTML 粘贴失败，已退回纯文本」。

- [ ] **Step 5: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_rich_body.py" -v`
Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_path2_fixes.py" -v`
Expected: PASS（原有路径二 9 项不回归）。

- [ ] **Step 6: 检查点**

备份 `win_utils.py`、`path2_gui.py`。

---

### Task 8: 发送服务、自动降级与删除路径三

**Files:**
- Modify: `app.py`
- Test: `tests/test_send_fallback.py`
- Move: `path3_smtp.py` → `backup/path3_smtp.py.20261212.bak`

**Interfaces:**
- Consumes: Task 5 的 `mailer.send_mail`、现有 `path2_gui.run`。
- Produces:
  - `resolve_draft(data, allow_empty=False)`：草稿新增 `body_html`，长度上限 2 MB。
  - `send_with_fallback(draft, allow_fallback=True, record=True) -> dict`：返回 `success/status/mode/message/primary_error/failed_recipients/sent_id`；`record=True` 时成功后写 `sent_store`。
  - 配置 `paths.path2.auto_fallback: True`、`paths.path2.fallback_require_idle: True`、顶层 `disable_body_template: False`。
  - `api_save_config` 的可保存字段增加 `disable_body_template`。
  - 删除 `import path3_smtp`、`DEFAULT_PATHS['path3']`、路径三归一化、`/api/path3/*`。

- [ ] **Step 1: 写失败测试**

`tests/test_send_fallback.py` 使用 `unittest.mock`：

```python
def test_zero_delivery_auth_failure_uses_path2(self):
    # mailer 返回 success=False, delivered_count=0, category=auth
    # path2 配置 enabled=True, dry_run=False, gate 通过
    # 断言 path2_gui.run 被调用，mode='path2_fallback'

def test_partial_delivery_does_not_fallback(self):
    # mailer 返回 status='partial', delivered_count=1, failed_recipients 非空
    # 断言 path2_gui.run 未被调用

def test_path2_dry_run_blocks_fallback(self):
    # path2 dry_run=True
    # 断言 path2_gui.run 未被调用，结果包含“备用路径处于试运行”
```

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_send_fallback.py" -v`
Expected: FAIL，`send_with_fallback` 不存在。

- [ ] **Step 3: 实现发送服务**

- `resolve_draft` 读取 `body_html`，缺失时为空字符串；超过 2 MB 返回错误。
- `send_with_fallback` 先调用 `mailer.send_mail(... body_html=draft.get('body_html'))`。
- 成功或部分成功直接返回，不降级；`record=True` 时调用 `sent_store.mark_sent` 并回填 `sent_id`。
- 失败时检查：`allow_fallback`、`auto_fallback`、`path2.enabled`、`not path2.dry_run`、`delivered_count == 0`、失败类别属于 `connect/auth/sender/config`。
- 调 `path2_gui.run(gui_draft, CONFIG, force=False, dry_run=False)`；`gui_draft['to_addrs'] = to + cc`。
- 返回 `mode='path2_fallback'` 与 `primary_error`；备用路径成功时也写 `sent_store`。
- 路径二 dry_run 或 gate 不通过时返回原 SMTP 失败，并附加提示。
- 在 `DEFAULT_CONFIG` 增加 `disable_body_template`，在 `api_save_config` 字段列表中包含该键。

- [ ] **Step 4: 删除路径三**

- 删除 import、默认配置、归一化、三个路由及 `api_paths_status` 中的 `relay` 字段。
- 将 `path3_smtp.py` 移入 `backup/`，确认 `grep -rn "path3" *.py` 无产品代码引用。
- 旧 `config.json` 中的 `paths.path3` 在加载时被忽略，不报错。

- [ ] **Step 5: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_send_fallback.py" -v`
Expected: PASS（3 项）。

- [ ] **Step 6: 检查点**

备份 `app.py`；确认 Flask 可导入：`D:\ruanjian\python\python.exe -c "import app; print(app.VERSION)"`。

---

### Task 9: 已发送 API、重发与导入 API

**Files:**
- Modify: `app.py`
- Modify: `audit.py`
- Test: `tests/test_api_contracts.py`

**Interfaces:**
- Consumes: Task 2/4/5/8。
- Produces:
  - `GET /api/files`：每项增加 `fingerprint/already_sent/sent_id`。
  - `GET /api/sent/files?limit=200`：`{success, records}`。
  - `POST /api/sent/resend`：`{sent_id, allow_changed?, resend_target?}`；`resend_target` 为 `failed|all`。
  - `POST /api/contacts/import_contacts`：`{text, default_factory?}`。
  - `POST /api/contacts/import_factory`：`{factory}`。
  - `audit.record_sent` 支持 `sent_id/file_fingerprint/failed_recipients/status`。
  - 发送成功后调用 `sent_store.mark_sent`。

- [ ] **Step 1: 写失败测试**

`tests/test_api_contracts.py` 使用 Flask `test_client`，并 mock `app.CONFIG`、`contacts_store`、`sent_store`、`mailer`：
- `/api/sent/files` 返回记录。
- `/api/sent/resend` 文件缺失返回 404；指纹变化且未带 `allow_changed` 返回 409；`resend_target='failed'` 只发失败地址。
- `/api/contacts/import_contacts` 返回 `added`。
- `/api/files` 对已成功指纹返回 `already_sent=true`。

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_api_contracts.py" -v`
Expected: FAIL，路由 404 或字段缺失。

- [ ] **Step 3: 实现已发送集成**

- `/api/send` 与 `/api/path2/run` 成功后调用 `sent_store.mark_sent`。
- `status='partial'` 也写记录，但 `is_sent` 不隐藏。
- `/api/files` 计算指纹并查 `sent_store.is_sent`。
- `/api/sent/resend` 通过 `safe_attachment_path` 定位文件；指纹变化时返回 409 与 `requires_confirmation`。
- 重发调用 `send_with_fallback`，不递归写旧记录；成功后生成新 `sent_id`。

- [ ] **Step 4: 实现导入 API**

- `/api/contacts/import_contacts` 调 `contacts_store.import_contacts`。
- `/api/contacts/import_factory` 调 `contacts_store.import_factory_contacts`。
- 审计日志记录数量，不记录正文。

- [ ] **Step 5: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_api_contracts.py" -v`
Expected: PASS。

- [ ] **Step 6: 检查点**

备份 `app.py`、`audit.py`。

---

### Task 10: 主页面结构与黑夜模式/富文本编辑器

**Files:**
- Modify: `static/index.html`
- Test: `tests/test_static_ui.py`

**Interfaces:**
- Consumes: Task 8 的配置键。
- Produces:
  - `:root` / `[data-theme="dark"]` CSS 变量。
  - 页头 `#themeToggle`。
  - `#mailBodyEditor`（`contenteditable`）与工具栏 `#editorToolbar`。
  - `#cfg-no-body-template` 复选框。
  - 删除路径三 Tab/面板；路径一按钮改为「生成/校验/打开 EML」。

- [ ] **Step 1: 写失败测试**

`tests/test_static_ui.py` 读取 `static/index.html`，断言：
- 包含 `data-theme="dark"`、`id="themeToggle"`。
- 包含 `id="mailBodyEditor"`、`contenteditable="true"`。
- 包含 `id="cfg-no-body-template"`。
- 不包含 `data-tab="path3"`、`id="panel-path3"`、`/api/path3/`。
- 不包含 `path1SmtpSend`、`p1-trigger`、`p1-deliver` 按钮。

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_static_ui.py" -v`
Expected: FAIL。

- [ ] **Step 3: 实现结构与样式**

- 用 CSS 变量替换主背景、卡片、文字、边框、输入框、表头、状态色。
- 增加暗色覆盖：`.card`、`.file-item`、`.path-notice`、`.check-item`、`.status`、`.rich-editor`、`table`、`input`、`select`、`textarea`。
- 富文本工具栏包含字体、字号、B/I/U/S、颜色、对齐、列表、链接、清除格式按钮。
- 路径三面板整段删除；路径一保留 EML 生成/校验/打开。
- 在「邮件配置」增加「不使用正文模板」复选框。

- [ ] **Step 4: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_static_ui.py" -v`
Expected: PASS。

- [ ] **Step 5: 检查点**

备份 `static/index.html`。

---

### Task 11: 主页面脚本：富文本、模板、文件去重、发送降级

**Files:**
- Modify: `static/index.html`
- Test: `tests/test_static_ui.py`

**Interfaces:**
- Consumes: Task 9 API 字段、Task 10 DOM。
- Produces:
  - `getDraft()` 返回 `body` 与 `body_html`。
  - `loadDraft()` 不再替换 `{filename}`；`disable_body_template` 为真时不清空/不填充正文。
  - `loadFiles()` 展示 `already_sent` 并默认隐藏。
  - `sendMail()` 展示 `mode/primary_error/failed_recipients`。
  - `path2Run()` 提交 `body_html`。
  - 主题切换 JS 与 `localStorage`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_static_ui.py` 增加断言：
- 包含 `body_html: document.getElementById('mailBodyEditor').innerHTML`。
- 不包含 `template.split('{filename}').join(name)`。
- 包含 `already_sent`、`primary_error`、`failed_recipients`。
- 包含 `localStorage.setItem('mail-theme'`。
- `path2Run` payload 含 `body_html`。

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_static_ui.py" -v`
Expected: FAIL。

- [ ] **Step 3: 实现脚本**

- 富文本命令：`document.execCommand('fontName'/'fontSize'/'bold'/'italic'/'underline'/'strikeThrough'/'foreColor'/'hiliteColor'/'justifyLeft'/'insertUnorderedList'/'createLink'/'removeFormat')`。
- 字号映射到 1–7，确保 Foxmail 可识别。
- `loadDraft`：主题仍为文件名；正文仅在未禁用模板时填模板；移除 `{filename}` 占位符。
- `loadFiles`：默认过滤 `already_sent`，提供「显示已发送」复选框；已发送项显示徽标。
- `sendMail`：成功后显示「主路径/备用路径」；失败显示中文失败收件人列表。
- 路径二请求带 `body_html`。
- 主题切换初始化：`localStorage` 优先，否则 `matchMedia('(prefers-color-scheme: dark)')`。

- [ ] **Step 4: 运行测试与 JS 语法检查**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_static_ui.py" -v`
Expected: PASS。
Run: 提取 `static/index.html` 最后一个 `<script>` 到临时 `.js`，执行 `node --check`。
Expected: 无语法错误。

- [ ] **Step 5: 检查点**

备份 `static/index.html`。

---

### Task 12: 管理页收件人卡片、厂区别名与导入

**Files:**
- Modify: `static/manage.html`
- Test: `tests/test_static_ui.py`

**Interfaces:**
- Consumes: Task 2/9 API。
- Produces:
  - `#factoryToCards`、`#factoryCcCards`、`#recipientQuickAdd`。
  - `#factoryAliases` 输入。
  - `#importFactorySelect`、`#importFactoryBtn`。
  - `#contactImportText`、`#contactImportBtn`。
  - `renderRecipientCards()`、`addRecipientCard()`、`editRecipientCard()`、`deleteRecipientCard()`。

- [ ] **Step 1: 写失败测试**

断言 `static/manage.html` 包含上述 ID 与函数名；包含 `event.stopPropagation()`；不包含仅有的 `importGlobal()` 单一入口。

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_static_ui.py" -v`
Expected: FAIL。

- [ ] **Step 3: 实现卡片与导入**

- 卡片单行 flex，邮箱 `text-overflow: ellipsis`，右侧横向「编辑/删除」。
- 卡片 `onclick` 进入编辑；按钮 `event.stopPropagation()`。
- 卡片与批量文本框双向同步。
- 厂区别名输入保存到 `aliases`。
- 通讯录面板增加厂区导入选择器与批量文本导入折叠区。
- 通讯录表格行整行点击编辑。

- [ ] **Step 4: 运行测试确认通过**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_static_ui.py" -v`
Expected: PASS。

- [ ] **Step 5: 检查点**

备份 `static/manage.html`。

---

### Task 13: 管理页已发送重发、失败原因与黑夜模式

**Files:**
- Modify: `static/manage.html`
- Test: `tests/test_static_ui.py`

**Interfaces:**
- Consumes: Task 9 的 `/api/sent/files`、`/api/sent/resend`。
- Produces:
  - 已发送表新增「操作」列与「重新发送」按钮。
  - 失败列显示中文 `failed_recipients`。
  - 与主页面相同的主题变量与 `#themeToggle`。

- [ ] **Step 1: 写失败测试**

断言包含 `resendSentRecord`、`/api/sent/resend`、`allow_changed`、`resend_target`、`data-theme="dark"`、`themeToggle`。

- [ ] **Step 2: 运行测试确认失败**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_static_ui.py" -v`
Expected: FAIL。

- [ ] **Step 3: 实现已发送页**

- 从 `/api/sent/files` 加载记录，表格列：时间、方式、厂区、收件人/抄送、主题/附件、状态、失败原因、操作。
- `resendSentRecord(sentId)` 先确认；409 时提示文件已变化，二次确认后带 `allow_changed=true`。
- 部分失败记录默认 `resend_target='failed'`；完整成功记录 `resend_target='all'`。
- 状态徽标：成功/部分失败/失败。
- 加入暗色变量与主题切换，复用主页面逻辑。

- [ ] **Step 4: 运行测试与 JS 语法检查**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -p "test_static_ui.py" -v`
Expected: PASS。
Run: 提取 `static/manage.html` 最后一个 `<script>` 到临时 `.js`，执行 `node --check`。
Expected: 无语法错误。

- [ ] **Step 5: 检查点**

备份 `static/manage.html`。

---

### Task 14: 文档、版本与全量回归/构建

**Files:**
- Modify: `app.py`（`VERSION = '1.4.0'`）
- Modify: `操作帮助.md`
- Modify: `邮件发送工具.spec`（如新增模块需要 hiddenimports）
- Delete/Move: `path3_smtp.py`
- Test: 全部 `tests/`

- [ ] **Step 1: 更新版本文档**

- `VERSION = '1.4.0'`。
- `操作帮助.md` 删除路径三章节，增加：SMTP 主路径 + Foxmail 备用、富文本、模板开关、收件人卡片、厂区别名、已发送去重/重发、失败原因、黑夜模式。
- 文档明确路径一仅 EML 存档。

- [ ] **Step 2: 全量语法检查**

Run: `D:\ruanjian\python\python.exe -m py_compile app.py mailer.py path1_eml.py path2_gui.py win_utils.py contacts_store.py sent_store.py audit.py preflight.py`
Expected: 无输出、退出码 0。
Run: 提取两个 HTML 的脚本并分别 `node --check`。
Expected: 无语法错误。

- [ ] **Step 3: 全量单元测试**

Run: `D:\ruanjian\python\python.exe -m unittest discover -s tests -v`
Expected: 全部 PASS，包括原有 `test_path2_fixes.py` 9 项和新增测试。

- [ ] **Step 4: 接口烟测**

启动：`D:\ruanjian\python\python.exe app.py`
检查：
- `GET /api/config` 返回 `version=1.4.0`，无 `paths.path3`。
- `GET /api/files` 返回 `already_sent` 字段。
- `GET /api/sent/files` 返回 `success=true`。
- `GET /api/contacts` 正常。
- 页面加载无 404；路径三 Tab 不存在。
Expected: 所有请求 200，字段存在。

- [ ] **Step 5: 构建**

Run: `D:\ruanjian\python\python.exe -m PyInstaller --noconfirm 邮件发送工具.spec`
Expected: 构建成功，生成 `dist\邮件发送工具\邮件发送工具.exe`。
记录 SHA-256，版本号 1.4.0。
不覆盖 F 盘部署。

- [ ] **Step 6: 手工视觉检查**

- 主页面/管理页切换黑夜模式并刷新，确认持久化。
- 富文本字体、字号、下划线、链接在编辑器内可见；Foxmail 手工粘贴验证 HTML。
- 收件人卡片整行点击、横向按钮、长邮箱省略号。
- 已发送页重发按钮与失败原因显示。

- [ ] **Step 7: 检查点**

备份 `dist` 构建产物；更新设计/计划文档中的实际测试结果。

---

## 实际执行结果（2026-12-12）

- 全量单元测试：`python -m unittest discover -s tests -v` → **62/62 PASS**（含 `test_static_ui.py` 20 项）。
- 语法检查：`py_compile` 全部模块通过；`index.html` / `manage.html` 脚本 `node --check` 通过。
- 接口烟测（`--web --port 5199`）：
  - `GET /api/config` → `version=1.4.0`，`paths` 仅含 `path1/path2`；
  - `GET /api/files` → `success=true`，含 `already_sent`；
  - `GET /api/sent/files` → `success=true`；
  - `GET /api/contacts` → `success=true`；
  - `GET /`、`GET /manage` → 200。
- 构建：`PyInstaller --noconfirm 邮件发送工具.spec` 成功；产物 `dist\邮件发送工具\邮件发送工具.exe`，大小 9,314,526 字节，
  SHA-256 `dc223b0067326dd0dc4d710f2519d195f7cfffbde43aa1d183ba27a46b80e4a8`。
- 回归修复（2026-12-12 13:5x）：`/api/send` 成功后 `audit.record_sent` 因 `mode`/`status` 重复关键字抛 TypeError 导致 HTTP 500（邮件实际已发出）；
  `audit.record_sent` 现在过滤与显式参数冲突的扩展字段，且审计日志失败不影响发送结果；`/api/send` 改为按实际 `mode` 记录。
  新增 `tests/test_audit.py` 2 项 RED→GREEN，全量 **64/64 PASS**。
- 构建产物备份：`backup\dist-v1.4.0\`；静态页面与源码逐字节一致。
- 现场 4 问题修复（2026-12-12 13:5x）：
  1. `sendMail()` 成功（含 partial）后调用 `loadFiles()`，文件列表与已发送状态无需手工刷新；
  2. `mailer.parse_sender()` 解析 `显示名<邮箱地址>`，`From` 头用 `formataddr` 规范化，SMTP envelope 只用纯地址；无效发件人按 config 错误返回；
  3. 补全 RFC 5322 `Date` 与 `Message-ID` 头（原报文只有 Content-Type/MIME-Version/From/To/Subject），与标准 SMTP 客户端一致，降低 Outlook 延迟收取/垃圾评分；
  4. `loadDraft()` 移除模板中的 `{filename}` 占位符（配置模板为 `请查收附件：{filename}`，原实现原样发送）。
  新增 `tests/test_mail_headers.py` 5 项、`tests/test_static_ui.py` 2 项，均 RED→GREEN；全量 **71/71 PASS**；`py_compile` 与两页 `node --check` 通过；接口烟测全部 200；重新构建 size=9,315,438，SHA-256 `291c85e114bf973e1704e6569226e1bd8897a9317455c8320b668a02ee8bc976`，`backup\dist-v1.4.0\` 已刷新。
- 第 7 项澄清修正（2026-12-12 14:0x）：原意是**正文模板本身**支持字体/字号/下划线/超链接等富文本，而非只给实际正文加工具栏。已将模板 `textarea#cfg-body-template` 替换为 `#templateEditor`（contenteditable）+ `#templateToolbar`；模板以 HTML 存入 `body_template`，`loadDraft()` 用 `innerHTML` 将模板及格式写入正文，并继续移除 `{filename}`；旧纯文本模板自动转义并按换行渲染。新增 3 项静态测试 RED→GREEN，全量 **74/74 PASS**；重新构建后 exe 未变（静态资源在 `_internal`），`_internal/static/index.html` SHA-256 `5f4978de9221aba4848102b99edb08b2ae47d9b24c708fdd7f6783b7cd0fedd3`，`backup\dist-v1.4.0\` 已刷新。
- 路径一测试入口恢复 + 邮箱格式修复（2026-12-12）：
  1. 路径一恢复「投递方式 / Foxmail.exe / 发件箱目录 / 收发快捷键」配置，以及「📤 用 SMTP 直接发送」「📥 投递 EML」「⚡ 触发 Foxmail 收发」按钮；EML 列表每行增加「选用 / 投递」。`path1SmtpSend()` 直接调用 `sendMail()`，与主发送共用 SMTP 配置与降级逻辑；`path1Deliver()` 支持 `needs_confirm` 二次确认；`applyPathsConfig()`/`buildPathsPayload()` 同步新字段。
  2. `static/manage.html` 的 `splitEmails()` 改为与后端 `_parse_emails()` 一致：先按行提取 `显示名<邮箱地址>` 中的地址，再切分剩余文本且只校验含 `@` 的片段，`mercerz8<user@example.com>` 与 `Mercer Z8 <...>` 均可通过。
  新增/更新 `tests/test_static_ui.py` 4 项与 `tests/test_contacts_parsing.py` 2 项，RED→GREEN；全量 **79/79 PASS**；`py_compile` 与两页 `node --check` 通过，另用 node 验证 `splitEmails` 四种输入行为；接口烟测 `/`、`/manage`、`/api/path1/list`、`/api/paths/status` 均 200；重新构建后 exe SHA-256 仍为 `291c85e114bf973e1704e6569226e1bd8897a9317455c8320b668a02ee8bc976`（静态资源不在 exe 内），`_internal/static/index.html` SHA-256 `97e60f82894a9d309d0beeed7bca534b72d678591390b56f4dd0c914a3e242d7`，`_internal/static/manage.html` SHA-256 `29f0fe9731068af51bc058b68946753c7da60c70539ec011c9f7c46258807d7f`，`backup\dist-v1.4.0\` 已刷新。
- 厂区完整条目 + 路径二独立页（2026-12-12）：
  1. 厂区收件人/抄送条目支持并保留 `姓名 厂别 <邮箱地址>`：`contacts_store.normalize_entries()` / `entry_email()` / `_canonical_entry()` 保留姓名与厂别，`resolve_lists()` 同时返回纯地址 `to/cc` 与完整条目 `to_entries/cc_entries`；`upsert_factory()`、`import_factory_contacts()` 不再只截取 `<>` 内地址。`static/manage.html` 的 `parseEmailEntries()` 返回 `entries`，收件人卡片、快速添加、编辑、删除、通讯录加入与保存均使用完整条目。
  2. 备用发送路径新增「填入完整信息」选项（`paths.path2.fill_full_info`，默认开启）：勾选时 `path2_gui.recipient_text()` 写入 `姓名 厂别 <邮箱>`，取消时只写纯地址；收件人与抄送条目一起合并进 Foxmail 单一收件人框。
  3. 路径二拆分独立页 `static/path2.html`（路由 `GET /path2`）：包含草稿输入（厂区/附件/主题/正文）、路径二参数、按需「读取状态/预检/窗口探测/控件探测/执行/强制运行」；主页删除路径二 Tab、面板与 JS，不再调用 `loadPathsStatus()`，窗口与 pywinauto 探测仅在 `/path2` 按需触发。
  新增/更新 `tests/test_contacts_parsing.py` 3 项、`tests/test_path2_full_info.py` 3 项、`tests/test_static_ui.py`（路径二独立页/主页移除/工厂条目）、`tests/test_api_contracts.py`（`/path2` 路由），全量 **92/92 PASS**；`py_compile` 与三页 `node --check` 通过；node 行为验证条目解析 6 组输入；接口烟测 `/`、`/path2`、`/manage`、`/api/path1/list` 均 200。
  重新构建：exe 大小 9,318,061 字节，SHA-256 `d809cb1b110954588ad7ed41c941b8857c9474b6f72bdc5f5ecc57aa1df165f4`；`_internal/static/index.html` SHA-256 `b1992a7c2a4de3f28de1f41261531d405bd88ac0b654c853658b1481c5ccad3f`、`path2.html` SHA-256 `d45b0a6b7efef024af1a07ab569271d1ff9f28ca30eab22cb11656cc22c37ad9`、`manage.html` SHA-256 `d9f1939751d22dddbfbb218b6a54c6733a8c2d82e19805f99dfacc52f471a5ec`；`backup\dist-v1.4.0\` 已刷新。
- 完整信息升级为全局选项（2026-12-12，用户澄清）：
  「填入完整信息」不再只属于路径二，改为 `config.json` 顶层 `fill_full_info`（默认 true），主页厂区名单下方提供复选框，三条通道共用：
  1. 主 SMTP：勾选时 `To`/`Cc` 头使用 `姓名 厂别 <邮箱>`（`mailer.address_header()`，SMTP envelope 仍为纯地址）；取消只写地址；
  2. 路径一 EML：`path1_eml.build_eml()` 新增 `to_entries/cc_entries`，同样按开关生成头部；
  3. 路径二：`path2_gui._path2_config()` 优先读取顶层 `fill_full_info`，`/path2` 复选框与主页同步并保存到同一字段；执行时也可临时携带该值。
  `/api/paths/status` 返回 `fill_full_info`；主页收件人预览随开关切换完整条目/纯地址。
  新增/更新 `tests/test_mail_headers.py` 3 项、`tests/test_send_fallback.py` 2 项、`tests/test_path2_full_info.py` 2 项、`tests/test_static_ui.py` 2 项，全量 **101/101 PASS**；`py_compile` 与三页 `node --check` 通过；接口烟测 `/`、`/path2`、`/manage`、`/api/config`、`/api/path1/list`、`/api/paths/status` 正常。
  重新构建：exe 大小 9,319,085 字节，SHA-256 `3c937fcb39cc2ae0e622bc560a76dedfbdcbaee31aaa22d375699d4cadeb17ba`；`_internal/static/index.html` SHA-256 `a12be97f...`、`path2.html` SHA-256 `e6a5b70a...`；`backup\dist-v1.4.0\` 已刷新。
- P0/P1/P2 功能轮（2026-12-12 19:0x）：
  1. **P0 Foxmail 已发送同步**：新增 `foxmail_sync.py`，SMTP 直发成功后把同一封 MIME 原文通过 IMAP `APPEND` 写入服务器「已发送」（QQ 邮箱为 `Sent Messages`），Foxmail 作为 IMAP 客户端自动同步显示。复用 SMTP 账号/授权码，`smtp.qq.com → imap.qq.com` 等主机自动推导；`config.json` 新增 `foxmail_sync`（默认 true）、`foxmail_imap_host/port/ssl/folder/timeout`；主页邮件配置增加对应 UI。MIME 原文仅服务端 `send_with_fallback` 捕获，返回前端前移除；同步失败只附加 `foxmail_sync` 状态，不影响发送结果和已发送记录。
     实机验证：测试邮件主题 `Foxmail Sent Sync Test 20261212 190419` 发送到本账号，接口返回 `foxmail_sync={"attempted":true,"success":true,"folder":"Sent Messages"}`；IMAP `Sent Messages` 中为第 18 封；`sent.box` 与 `Mails\Index` 于 19:04 更新；Foxmail「已发送邮件」截图首条即该邮件（时间显示「刚刚」）。
  2. **P1 嵌套厂别匹配**：`contacts_store.parse_nested_factories()` 解析 `主要厂别-嵌套厂别1；嵌套厂别2`（也接受纯列表），去重、忽略主厂别自身、ASCII 名称统一大写；`upsert_factory()` 持久化 `nested_factories`。`match_factory()` 仅当嵌套厂别本身已配置为厂区、且出现在主厂别之后时，取最靠后的嵌套厂别；未配置或位置不合法时回退原有类别+长度匹配，不影响既有行为。管理页新增「厂别匹配配置」输入与列表「嵌套 …」展示。
     Mock 验证：`J6-6研发线加硬硝酸钾测试结果20261118-IPQC送样_J10-1` → `J10-1`；时点分送样同名文件 → `J10-2`（配置了两组时）；无嵌套 → `J6-6研发线`；嵌套在主厂别之前 → 仍 `J6-6研发线`。
  3. **P2 文件类型识别**：新增 `file_types.py`，`-IPQC送样_` → `ipqc`，`-时点分送样_` → `bulk`；兼容大小写、全角 `－`/`＿`，并识别现场真实无下划线结尾的 `...-IPQC送样.xlsx`、`...-时点分送样.xls`；两类标记同时存在按 IPQC。`/api/files` 每项返回 `file_type`/`file_type_label`，主页文件列表显示「IPQC 测试文件」/「大货生产文件」徽标。
     实目录 `D:\wenjian\python\jiance\IPQC_test` 5 个文件 5/5 识别为 `ipqc`；`/api/files` 对大货样例返回 `bulk` + 「大货生产文件」。
  新增 `tests/test_foxmail_sync.py` 9 项、`tests/test_factory_nested.py` 9 项、`tests/test_file_types.py` 9 项，并更新 `test_mail_headers.py`、`test_send_fallback.py`、`test_api_contracts.py`、`test_static_ui.py`；全量 **137/137 PASS**；`py_compile` 与三页 `node --check` 通过；接口烟测 `/`、`/path2`、`/manage`、`/api/config`、`/api/files`、`/api/contacts`、`/api/paths/status` 均 200。
  重新构建：exe 大小 9,356,667 字节，SHA-256 `37b8b826cfb4a0c23538bd21922f37a6ff29a49400839e9ec494ec89a10936df`；`_internal/static/index.html` `eb69605d...`、`manage.html` `f73848f3...`、`path2.html` `e6a5b70a...`；`backup\dist-v1.4.0\` 已刷新；打包 exe `--web --port 5199` 烟测 `/`、`/manage` 200。
  说明：当前 `data/contacts.json` 只有 `J6-1` 厂区，嵌套匹配用隔离测试数据验证；用户需在管理页为 J6-6 配置 `J6-6-J10-1；J10-2` 并补建 J10-1/J10-2 名单后，实机嵌套文件名才会命中。
- 按文件类型分流收件人（2026-12-12，用户澄清）：IPQC 与大货文件要发给两拨不同的人，但不要求每个厂区配两套名单。采用「伴生厂区」规则：IPQC 文件优先使用名为「匹配厂区名+IPQC」的厂区名单（如匹配 J6-1 时改用 J6-1IPQC），伴生厂区不存在或名单为空时回退原厂区；大货/未识别类型始终使用原厂区。没有 IPQC 文件的厂区无需任何额外配置。
  - `contacts_store.resolve_lists()` 新增 `file_type` 参数与 `recipient_factory` / `type_routed` 返回字段；伴生名兼容 `<厂区>IPQC`、`<厂区>-IPQC`、`<厂区>_IPQC`，以及厂区名带中文后缀时的纯编码形式（如 `J6-2研发线` → `J6-2IPQC`）；`factory` 仍返回匹配到的原厂区，供记录/审计使用。
  - `app.resolve_recipients()` 从附件名或用 `file_type` 判定类型，`/api/send`、`/api/sent/resend`、`/api/path1/prepare`、`/api/path2/run` 共享；`/api/contacts/resolve` 支持 `file` / `attachment` / `file_name` / `file_type` 参数。
  - 主页与 `/path2` 收件人预览会带上当前附件并显示「按文件类型改用名单：J6-1IPQC」；管理页厂区表单增加伴生名单说明。
  新增 `tests/test_type_recipients.py` 12 项 RED→GREEN，静态契约 3 项；全量 **152/152 PASS**；`py_compile` 与三页 `node --check` 通过；源码与打包 exe 烟测 `/`、`/manage`、`/path2`、`/api/contacts/resolve` 均 200。
  重新构建：exe 大小 9,358,476 字节，SHA-256 `1f158bef18a47f3776f6fe16f216ed05a66d0cd816189193c507181ed40d5c69`；`_internal/static/index.html` `8d970f0d...`、`manage.html` `856324f5...`、`path2.html` `e07c946a...`；`backup\dist-v1.4.0\` 已刷新；端口 5201 烟测后已关闭。
  使用方式：在管理页新建 `J6-1`（大货名单）与 `J6-1IPQC`（IPQC 名单）两条厂区；发送 `...-IPQC送样_...` 文件自动用后者，发送 `...-时点分送样_...` 或未识别类型自动用前者。当前 `data/contacts.json` 仍只有 J6-1，需用户按需补建伴生厂区后实机生效。
- 未覆盖 F 盘部署。
- 手工视觉检查（黑夜模式持久化、富文本在 Foxmail 中的粘贴效果、收件人卡片交互、已发送重发、`/path2` 实机执行）需在实际 Windows 桌面与 Foxmail 环境由用户执行。
