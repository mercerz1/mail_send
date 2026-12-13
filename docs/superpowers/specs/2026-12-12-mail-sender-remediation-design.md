# 邮件发送工具 12 项整改设计（v1.4.0）

日期：2026-12-12
状态：已确认推荐方案，进入实施计划
适用项目：`D:\wenjian\python\jiance\mail_sender`

## 1. 意图与背景

测试反馈集中在四类问题：

1. 发送链路过多，路径三实测不可用，仍占用配置、页面与维护成本。
2. 收件人格式、厂区/抄送导入、通讯录文本导入存在解析缺陷，导致回退全局收件人或无法导入。
3. 正文编辑、模板、收件人卡片、厂区匹配等交互不满足现场使用习惯。
4. 已发送文件无法去重/重发，失败原因不可读，缺少黑夜模式。

本次整改在现有 Flask + 原生 HTML/JS + PyInstaller 架构内完成，不引入新前端框架，不改动 SMTP 密码的 DPAPI 存储与掩码规则。

## 2. 目标

- 发送链路收敛为「SMTP 主路径 + 路径二 Foxmail 备用路径」，删除路径三。
- 收件人/通讯录导入支持公司格式 `用户名<邮箱>`、`姓名 厂别 <邮箱>`，并去重。
- 厂区匹配兼容 IPQC 文件名规则，避免错误回退全局收件人。
- 正文支持富文本，并与 Foxmail 撰写工具栏兼容。
- 新增正文模板开关、已发送文件唯一标识、去重与重发、中文失败原因。
- 两个页面完整支持黑夜模式。
- 全部修改通过单元测试、接口回归、构建回归；不破坏路径二既有能力。

## 3. 非目标

- 本次不解决 SMTP 发件人身份策略（`553 Mail from must equal authorized user`）的最终方案；该问题按用户要求留待后续测试后处理。
- 不引入数据库、前端框架、构建工具链。
- 不改变密码/授权码的安全约束：不打印、不记录、不写入记忆，页面继续使用 `******` 掩码。
- 不改变路径二「单 STA worker、前台校验、Foxmail 进程校验」的安全模型。

## 4. 方案选择

### 4.1 发送链路

考虑过三种方案：

- A. 仅保留 SMTP，不自动降级：实现最简单，但 Foxmail 已登录而 SMTP 授权失败时没有可用退路。
- B. SMTP 主路径 + 路径二自动降级，路径一保留为 EML 存档，删除路径三：**采用**。保留已有 EML 能力，同时让发送链路清晰、可自动恢复。
- C. 三条路径全部保留，仅隐藏路径三：改动小，但没有真正删除不可用逻辑，维护成本仍在。

采用 B。路径一不再出现在「发送路径」中，只作为「导出 EML 存档」工具；路径二既可由用户手动执行，也可作为 SMTP 零送达时的自动备用。

### 4.2 自动降级触发条件

为避免重复发送，自动降级必须同时满足：

1. 用户本次是真实发送，不是试运行。
2. 配置开启 `auto_fallback`。
3. SMTP 结果中没有任何收件人送达（`delivered_count == 0`）。
4. 失败类别属于连接、认证、发件人策略、服务器不可用等整体性错误；不是「部分收件人邮箱已满/地址不存在」这类收件人级错误。
5. 路径二可用：Foxmail 可定位、当前不在试运行保护范围、单 worker 未忙。

不满足时保留 SMTP 原始失败结果，不触发 Foxmail，避免同一封邮件被发送两次。

### 4.3 富文本

考虑过：

- A. 继续纯文本，仅增加 Markdown：Foxmail 兼容性差。
- B. `contenteditable` + `document.execCommand` 工具栏，SMTP 发送 `multipart/alternative`，路径二使用 Windows `CF_HTML` 剪贴板：**采用**。无需新依赖，Foxmail 对 HTML 剪贴板支持最好。
- C. 引入富文本库（Quill/TinyMCE）：体积和打包复杂度上升，不符合现有轻量架构。

### 4.4 已发送文件标识

采用 SHA-256 内容指纹 + 独立 `data/sent_files.json`。文件列表默认隐藏已成功发送的指纹，已发送页提供「重新发送」。相比仅用文件名/mtime，内容指纹不会被复制、重命名或重新导出绕过。

### 4.5 Builder 复核后的实现决策

以下为设计复核后由实现方定稿的细节，用户已确认总体推荐方案：

1. **自动降级与路径二开关**
   - 自动降级尊重 `paths.path2.enabled` 与 `paths.path2.dry_run`。
   - 路径二未启用或仍处于试运行时，不执行真实 Foxmail 发送；返回原 SMTP 失败并提示「备用路径未启用/处于试运行」。
   - 路径二的前置保护继续生效：`require_idle`、`idle_minutes`、`window_start/window_end` 均按现有 `evaluate_gate` 执行；自动降级调用 `path2_gui.run(..., force=False)`，不绕过保护。
   - SMTP 配置为空/占位地址、连接失败、认证失败、发件人策略失败均视为整体性错误，可触发降级；收件人级错误不触发。
2. **部分收件人成功**
   - 只要有至少一个收件人送达，整体请求标记为 `success=true`，但 `status='partial'`，并返回 `failed_recipients`。
   - `sent_store` 只把 `status='success'` 的文件指纹视为“已发送并隐藏”；`partial` 文件继续显示，并标记「部分失败」。
   - 重发 `partial` 记录时默认只发给失败收件人；用户可显式选择「同时重发给已成功收件人」。完整成功的记录重发时发给原全部收件人。
3. **厂区匹配优先级**
   - 先按类别：完整名称（4000）> 别名（3000）> 编码（2000）> 去后缀（1000）；同类别再按候选长度降序。
   - 编码候选使用边界匹配，避免 `J6-1` 误匹配 `J6-10`；`J6-10` 会优先命中更长的编码。
4. **重发文件一致性**
   - 重发按 `file_name` 在当前半成品文件夹定位文件，并计算当前 SHA-256。
   - 与记录指纹一致：直接重发。
   - 不一致：返回 `requires_confirmation=true`，页面提示「文件内容已变化」；用户确认后带 `allow_changed=true` 再发。
   - 文件缺失：返回明确错误，不重发。
5. **全局收件人解析**
   - `config.to_addrs` 在配置加载、保存以及 `resolve_lists` 回退时都走 `normalize_emails`，因此 `用户名<邮箱>` 等格式同样被正确提取。
6. **路径一保留范围**
   - 路径一 UI 只保留「生成 EML」「校验 EML」「打开 EML」。
   - 隐藏「投递」「触发收发」「用 SMTP 直接发送」入口，避免与“仅主路径 + 备用路径”冲突。
   - 后端旧接口暂不删除以兼容既有调用，但文档标注为存档工具，不属于发送链路。
7. **管理页控件**
   - 厂区编辑区新增「文件名别名（逗号分隔）」输入。
   - 通讯录面板新增「从厂区名单导入」选择器/按钮，以及「批量导入文本通讯录」折叠区（支持粘贴文本或选择 `.txt/.csv`）。
   - 厂区编辑区新增紧凑收件人/抄送卡片；通讯录表格行整行可点击编辑。

## 5. 详细设计

### 5.1 发送模块重构

涉及文件：`app.py`、`mailer.py`、`path1_eml.py`、`path2_gui.py`、`static/index.html`。

- 删除 `import path3_smtp`、`DEFAULT_PATHS['path3']`、路径三归一化、`/api/path3/*` 路由、页面路径三 Tab/面板/JS、文档路径三章节。
- `path3_smtp.py` 从源码目录移除；构建 spec 不包含该模块。
- `DEFAULT_PATHS` 只保留 `path1`、`path2`，新增：
  - `auto_fallback: True`
  - `fallback_require_idle: True`
- 顶层配置新增：
  - `disable_body_template: False`
- 新增共享发送服务（位于 `app.py` 内部函数，避免新增循环依赖）：
  - `_send_via_smtp(draft)`
  - `_fallback_allowed(result)`
  - `_send_with_fallback(draft, allow_fallback=True)`
- `/api/send` 改为调用 `_send_with_fallback`，返回中增加：
  - `mode`: `smtp` / `path2_fallback`
  - `primary_error`: SMTP 失败摘要（发生降级时）
  - `failed_recipients`: 收件人级失败列表
  - `sent_id`: 已发送记录 ID
- 路径二手动接口 `/api/path2/run` 保持不变；成功真实发送时同样写入已发送文件日志。
- 路径一接口保留，但页面文案改为「EML 存档（不发送）」，不参与自动降级。

### 5.2 收件人解析

涉及文件：`contacts_store.py`。

新增/调整：

- `extract_emails(value)`: 从字符串/数组提取有效地址，优先匹配 `<...>` 内地址，再处理裸地址。
- `normalize_emails(value)`: 返回 `(valid, invalid)`，大小写不敏感去重，保留首次出现的原始大小写。
- `parse_contact_lines(text, default_factory='')`: 解析通讯录文本，支持：
  - `张三 <zhangsan@x.com>`
  - `张三 J6-1 <zhangsan@x.com>`
  - `张三,J6-1,zhangsan@x.com`
  - 每行一个联系人；空行跳过。
  - 姓名取邮箱前第一个字段；剩余字段作为厂别；若厂别能匹配已配置厂区，则归一化为厂区正式名称。
- `_normalize(data)`: 工厂 `recipients`/`cc` 统一解析、去重，且 `cc` 不与 `recipients` 重复；通讯录按邮箱去重。
- `resolve_lists`: `to` 自身去重；`cc` 与 `to` 去重。
- `upsert_factory`: 使用新解析器，保存前去重。
- 新增 `import_contacts(text, default_factory='')`: 批量导入通讯录，已存在邮箱跳过或补全空字段。
- 新增 `import_factory_contacts(factory_id_or_name)`: 从厂区收件人/抄送导入通讯录，`cc` 条目角色为「抄送」，同一邮箱同时出现在两处时以「收件人」为准。

### 5.3 厂区匹配

涉及文件：`contacts_store.py`、`static/index.html`。

- 工厂数据增加可选 `aliases` 数组；旧数据无需迁移。
- `factory_match_candidates(factory)` 生成：
  1. 完整名称规范化值。
  2. 手工别名。
  3. 英文/数字厂区编码：名称开头的 `[A-Za-z0-9._-]+`，例如 `J6-1研发线` → `J6-1`。
  4. 去掉常见后缀（厂、厂区、线、基地、车间）后的名称。
- `match_factory(text)` 按「完整名称 > 别名 > 编码 > 去后缀」评分，最长候选优先；返回厂区正式名称。
- 评分规则保证：同时存在 `J6-1` 与 `J6-1研发线` 时，IPQC 文件名优先匹配完整编码 `J6-1`。
- 前端 `autoMatchFactory` 只作为兜底；文件列表以服务端 `matched_factory` 为准。

### 5.4 富文本正文与模板

涉及文件：`static/index.html`、`app.py`、`mailer.py`、`path1_eml.py`、`path2_gui.py`、`win_utils.py`。

前端：

- 将 `textarea#mailBody` 替换为工具栏 + `contenteditable#mailBodyEditor`。
- 工具栏支持：字体、字号、加粗、斜体、下划线、删除线、字体颜色、背景色、左/中/右对齐、无序/有序列表、超链接、清除格式。
- `getDraft()` 同时提交：
  - `body`: 编辑器纯文本（`innerText`）。
  - `body_html`: 编辑器 HTML（`innerHTML`）。
- `loadDraft()` 不再把文件名替换进正文；只按模板填充一次。
- 新增「不使用正文模板」复选框，对应 `disable_body_template`。开启后载入文件不自动填充正文，交由 Foxmail 自身模板处理。
- 模板中的 `{filename}` 不再自动替换；载入时移除该占位符，避免残留文件名。

后端：

- `resolve_draft` 接收并校验 `body_html`，限制长度（例如 2 MB）。
- `mailer.send_mail(..., body_html=None)` 使用 `multipart/mixed` 外层 + `multipart/alternative` 内层，纯文本与 HTML 双版本。
- `path1_eml.build_eml(..., body_html=None)` 在 `EmailMessage` 中增加 HTML alternative。
- `path2_gui` 新增 `body_html` 参数：
  - `win_utils.set_clipboard_html(html, plain_text)` 写入 `HTML Format` 与 `CF_UNICODETEXT`。
  - 正文写入优先 HTML 剪贴板；无 HTML 时退回纯文本。
  - 坐标兜底与 UIA 定位两条路径共用同一剪贴板函数。

### 5.5 收件人卡片与交互

涉及文件：`static/manage.html`。

- 厂区编辑区新增「收件人卡片」「抄送卡片」两个紧凑列表。
- 每个卡片单行：邮箱 + 横向「编辑/删除」按钮；整张卡片空白区域点击即进入编辑。
- 新增快速添加输入框与「收件人/抄送」选择。
- 保留折叠的「批量编辑」文本框，保存时与卡片同步。
- 通讯录表格行支持整行点击编辑；行内按钮使用 `event.stopPropagation()`，避免误触。
- 卡片尺寸紧凑，不依赖横向滚动条；长邮箱使用省略号与 `title` 展示完整地址。

### 5.6 已发送文件日志与重发

新增文件：`sent_store.py`。

存储：`data/sent_files.json`，原子写入，进程内锁。

记录结构：

```json
{
  "sent_id": "s_...",
  "fingerprint": "sha256:...",
  "file_name": "xxx.xlsx",
  "file_size": 12345,
  "factory": "J6-1",
  "to": ["a@x.com"],
  "cc": ["b@x.com"],
  "subject": "...",
  "body": "...",
  "body_html": "...",
  "mode": "smtp",
  "sent_at": "2026-12-12 10:00:00",
  "success": true,
  "message": "...",
  "failures": []
}
```

接口：

- `fingerprint_file(path)`: 流式 SHA-256，带 `(path, size, mtime)` 内存缓存。
- `mark_sent(...)`: 成功发送后写入，生成 `sent_id`。
- `is_sent(fingerprint)`: 是否已成功发送。
- `find(sent_id)`: 按 ID 查找。
- `list_records(limit)`: 新→旧。
- `/api/files` 返回 `fingerprint`、`already_sent`、`sent_id`；主页面默认隐藏已发送文件，提供「显示已发送」开关。
- `/api/sent/files` 返回已发送文件记录。
- `/api/sent/resend` 接收 `sent_id`，按当前半成品文件夹定位同名文件，校验存在后调用共享发送服务；重发使用原记录的收件人、抄送、主题、正文，生成新的 `sent_id`。
- 已发送页新增「重新发送」按钮与失败原因展示。
- `audit.record_sent` 增加 `sent_id`、`file_fingerprint`、`failed_recipients` 字段。

### 5.7 失败原因标准化

涉及文件：`mailer.py`、`audit.py`、`static/index.html`、`static/manage.html`。

- 新增 `classify_recipient_failure(code, reason)`，输出：
  - `category`: `mailbox_full` / `unknown_user` / `relay_denied` / `spam` / `temporary` / `auth` / `sender` / `other`
  - `message_cn`: 标准中文说明
- 常见映射：
  - `452/552`、`mailbox full/quota exceeded` →「收件人邮箱已满，无法接收新邮件」
  - `550 5.1.1`、`user unknown` →「收件人地址不存在或被服务器拒绝」
  - `550 5.7.1`、`relay denied` →「服务器拒绝转发到该收件人」
  - `554`、`spam` →「邮件被判定为垃圾邮件而拒绝」
  - `450/451/421` →「服务器暂时不可用，可稍后重试」
  - `530/535` →「SMTP 认证失败」
  - `553` →「发件人地址与登录账号不一致，服务器拒绝发信」
- `mailer.send_mail` 捕获 `SMTPRecipientsRefused`，并检查 `sendmail` 返回的 refused 字典；返回 `failed_recipients` 与 `delivered_count`。
- 部分收件人失败时，整体仍可返回成功，但 UI 必须列出失败地址与中文原因。
- 全部失败时不触发自动降级到路径二，除非错误类别是整体性连接/认证/发件人策略错误。

### 5.8 黑夜模式

涉及文件：`static/index.html`、`static/manage.html`。

- 两页统一使用 CSS 变量：背景、卡片、文字、弱化文字、边框、输入框、表头、状态色。
- 页头新增主题切换按钮；选择写入 `localStorage`。
- 首次访问遵循 `prefers-color-scheme`；用户手动选择后以保存值为准。
- 覆盖范围：页头、卡片、表格、表单、按钮、文件列表、路径面板、日志、状态提示、富文本编辑器、收件人卡片、已发送记录。
- 深色下保证输入框文字、占位符、链接、选中态、滚动条可读。

## 6. 接口变更清单

新增：

- `GET /api/sent/files`
- `POST /api/sent/resend`
- `POST /api/contacts/import_contacts`
- `POST /api/contacts/import_factory`
- `GET /api/sent/files`（管理页）

删除：

- `POST /api/path3/discover`
- `POST /api/path3/probe`
- `POST /api/path3/send`

调整：

- `POST /api/send`：增加 HTML、自动降级、失败明细、`sent_id`。
- `POST /api/path2/run`：支持 HTML 正文，成功后写已发送文件日志。
- `POST /api/path1/prepare`：支持 HTML alternative。
- `GET /api/files`：增加指纹与已发送状态。
- `GET /api/config`、`POST /api/config`：增加 `disable_body_template`、`paths.path2.auto_fallback`。

## 7. 回归测试

新增测试文件：

- `tests/test_contacts_parsing.py`
- `tests/test_factory_matching.py`
- `tests/test_mailer_failures.py`
- `tests/test_sent_store.py`
- `tests/test_rich_body.py`（HTML/CF_HTML 结构，不依赖 Foxmail）

覆盖场景：

1. `用户名<邮箱>`、`姓名 厂别 <邮箱>`、中英文分隔符、重复地址、非法地址。
2. 厂区收件人/抄送导入、去重、角色优先级。
3. IPQC 文件名匹配：`J6-1加硬硝酸钾测试结果20261212-IPQC10点30分送样.xlsx`。
4. 模板开关：开启/关闭时载入文件正文行为。
5. 文件名不再自动写入正文。
6. SMTP 邮箱已满、地址不存在、部分收件人失败的中文原因。
7. SHA-256 指纹、已发送去重、重新发送。
8. HTML 邮件结构、CF_HTML 头部偏移正确。
9. 暗色主题 CSS 变量与切换脚本语法检查（Node `--check`）。
10. 原有路径二 9 项单元测试全部通过。

手工/接口回归：

- 启动服务，检查 `/api/config`、`/api/files`、`/api/contacts`、`/api/sent/files`。
- 载入文件、编辑富文本、切换模板、发送到测试收件人。
- 模拟 SMTP 失败，确认自动降级只在零送达时触发。
- 管理页导入通讯录、编辑卡片、重发历史记录。
- 两页切换暗色并刷新，确认持久化。

构建：

- `py_compile` 全部 Python 文件。
- `node --check` 抽取后的前端脚本。
- PyInstaller 重新打包，输出 v1.4.0 `dist\邮件发送工具\邮件发送工具.exe`。
- 不覆盖 F 盘部署，除非用户明确要求。

## 8. 实施顺序

1. 数据层：解析器、导入、厂区匹配、`sent_store.py` + 单测。
2. 发送层：删除路径三、HTML 邮件、失败分类、自动降级 + 单测。
3. 接口层：新增/调整路由、配置归一化、已发送重发。
4. 页面层：富文本、模板开关、卡片、已发送页、黑夜模式。
5. 文档与构建：更新 `操作帮助.md`、版本号、spec、全量回归、打包。

## 9. 风险与控制

- **自动降级重复发送**：只在零送达 + 整体性错误时触发；记录 `primary_error` 与 `mode`。
- **HTML 剪贴板兼容性**：CF_HTML 偏移按 UTF-8 字节计算；失败时退回纯文本。
- **已发送指纹计算耗时**：按 `(path,size,mtime)` 缓存；只对文件列表中的 Excel 计算。
- **暗色模式遗漏**：用变量覆盖主要组件，并在两页做视觉检查。
- **路径三删除影响旧配置**：旧 `config.json` 中的 `paths.path3` 在加载时忽略，不报错；保存后不再写回。
- **路径一误用**：页面明确标注「仅导出 EML，不发送」。
