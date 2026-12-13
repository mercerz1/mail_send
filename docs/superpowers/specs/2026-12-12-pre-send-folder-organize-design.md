# 预发送邮件夹整理功能设计

日期：2026-12-12
项目：独立邮件发送工具（`mail_sender`，端口 5100）

## 1. 需求与意图

在邮件发送工具中新增一个**独立按钮/独立入口**，对“预发送邮件夹”做一次只读整理并展示结果：

- 预发送邮件夹 = `config.json` 中的 `semi_folder`（即主系统的 `SEMI_FINISHED_FOLDER`，当前为 `D:\wenjian\python\jiance\IPQC_test`）。
- 整理逻辑套用现有归档功能的**判定规则**：根目录 = 待发送，`YYYY-MM` 子文件夹 = 已归档。
- 明确不包含任何“整理动作”与“录入逻辑”：不移动、不复制、不删除、不重命名、不读取/写入 Excel 单元格内容，不调用 `rapid_organizer`，也不触发主系统的急录整理。

用户已确认的边界：

1. 整理对象是 `semi_folder`，不是 `outbox_eml`。
2. 不携带复制/粘贴/搬移等整理动作。
3. “清理超过保留期限的已归档邮件”采用**仅逻辑清理**：从结果中排除并统计，磁盘文件原样保留。
4. 功能由一个单独的按钮单独触发，不做后台自动定时整理。

## 2. 目标

- 按发送时间（文件 `mtime`）排序，默认新→旧，可切换旧→新。
- 按收件人分类：以文件匹配到的厂区为单位分组，展示该厂区解析出的收件人/抄送；未匹配厂区的文件归入“未识别厂区（全局收件人）”。
- 标记待发送邮件的优先级：
  - 自动规则：未发送且等待超过阈值 → 高；未发送且未超阈值 → 普通；已发送仍留在根目录 → 低（待归档）。
  - 手动标记可覆盖自动结果，并持久化。
- 已归档且超过保留期限的文件：标记为“逻辑清理”，默认不出现在明细中，只给数量和体积统计；可通过开关查看，绝不删除。
- 规则可配置：保留天数、逾期待发小时数、排序方向、是否显示已归档明细。
- 所有接口有异常兜底，操作写入 `audit` 日志。
- 不改变现有 SMTP 发送、路径一 EML、路径二 GUI、`/api/files`、通讯录等任何行为。

## 3. 非目标 / 反目标

非目标：

- 不做文件搬移、复制、删除、重命名、归档动作。
- 不做定时/后台自动整理（仅手动按钮触发）。
- 不录入、不清空、不修改任何 Excel 内容（不打开工作簿）。
- 不递归扫描未知子目录；不跟随符号链接/快捷方式。
- 不改造 `rapid_organizer.py`，也不在打包后依赖主项目目录。

反目标（即使技术上可用也算失败）：

- 任何情况下删除或移动用户在 `semi_folder` 中的文件。
- 因新增接口导致原发送流程报错或变慢。
- 把过期归档文件当成待发送文件展示。

## 4. 现状与约束

- `semi_folder` 当前结构：根目录存放待发送 Excel，子文件夹 `2026-10`、`2026-11` 为归档月份目录。
- 现有 `list_factory_files()` 只列根目录、不递归、不分归档；`/api/files` 被主页与 path2 页共用，不能随意改语义。
- 现有归档规则（`rapid_organizer.py`）中可复用的部分：
  - 月份目录命名 `YYYY-MM`；
  - 厂区前缀识别（`J\d+(-数字)?`，研发线/生产线按文件名区分）；
  - “根目录 = 待整理，月份目录 = 已归档”的语义。
- 现有可复用模块：`contacts_store.match_factory()/resolve_lists()`、`sent_store.list_records()/fingerprint_file()`、`audit.log_event()`。
- 打包环境：`D:\ruanjian\python312`（3.12.6）；mail_sender 为独立打包项目，不能 import 主项目模块。

## 5. 方案比较与选择

| 方案 | 内容 | 取舍 |
| --- | --- | --- |
| A（选用） | 新建 `pre_send_organizer.py` + `data/pre_send_state.json`；`app.py` 只加接口；主页新增独立卡片/按钮 | 模块化、可独立测试、不影响现有发送链路；多两个文件 |
| B | 全部写进 `app.py`，扩展现有 `/api/files` 和“选择文件”卡片 | 文件少，但 `app.py` 已 1489 行，接口被 path2 页共用，牵连风险高 |
| C | 直接 import 主项目 `rapid_organizer.py` | 打包后不可用；且其核心是搬移/复刻写操作，与“无整理动作”冲突 |

选用 A，并按用户要求把入口做成主页上一个单独按钮、单独触发。

## 6. 详细设计

### 6.1 新模块 `pre_send_organizer.py`

纯函数 + 一个本地状态文件，不依赖 Flask。

常量：

- `EXCEL_EXTS = ('.xlsx', '.xls')`
- `MONTH_DIR_RE = ^\d{4}-\d{2}$`
- `DATE_DIR_RE = ^\d{8}$`（月份目录内可能再套日期目录，递归一层）
- `FACTORY_RE = ^J\d+(?:[-－]\d+)?`（忽略大小写，与现有归档规则一致）

默认规则：

```python
DEFAULTS = {
    'retention_days': 90,
    'high_after_hours': 24,
    'sort_order': 'desc',
    'include_archived': True,
}
```

`normalize_rules(raw)`：

- `retention_days` 取整并夹在 1..3650；
- `high_after_hours` 取整并夹在 1..87600；
- `sort_order` 仅允许 `desc`/`asc`；
- `include_archived` 转布尔；
- 非法值回退默认，不抛异常。

`scan(semi_folder, rules, now=None)`：

- `semi_folder` 不存在/不是目录 → `{'success': False, 'message': '半文件夹不存在：...'}`。
- 根目录 Excel → `archived=False`，`send_ts=mtime`。
- 根目录下匹配 `YYYY-MM` 的子目录：递归其内（含 `YYYYMMDD` 子目录）的 Excel → `archived=True`，`month_dir='2026-11'`，`send_ts` 同样取文件 `mtime`。
- 文件名以 `~$` 开头（Office 打开时的锁文件）、`._` 开头、非 Excel 的文件一律跳过；`副本`、QMS 生成文件、非 IPQC 文件照常列出（不做额外排除）。
- 其它目录/文件一律跳过。
- 每个文件记录：`name`、`rel_path`（相对 `semi_folder` 的 POSIX 路径）、`size`、`mtime`、`send_ts`、`send_time`（`YYYY-MM-DD HH:MM:SS`）、`age_days`、`age_hours`、`factory`（文件名前缀）、`matched_factory`（`contacts_store.match_factory`，仅作已配置提示）、`archived`、`month_dir`、`sent`（仅根目录文件计算：指纹命中 `sent_store` 成功记录即为已发送，与现有 `/api/files` 的 `already_sent` 语义一致）、`priority`、`priority_reason`、`expired`。
- `expired = archived and age_days > retention_days`；年龄基准统一为文件 `mtime`，不解析文件名中的日期，也不以月份目录名推算。
- 排序：按 `send_ts`，方向由 `rules['sort_order']` 决定。
- 指纹/已发送判定只对根目录待发送文件执行，避免对大量归档文件重复哈希。

`build_groups(pending_files, global_to)`：

- **分组键以文件名前缀为准**（`FACTORY_RE` 提取后统一大写、全角连字符转半角），`J6-6` 与 `J6-6研发线` 按项目既有规则视为**两个独立分组**；无前缀的文件归入“未识别厂区”。
- `contacts_store.match_factory()` 只作为“是否已配置名单”的提示，不覆盖分组键（它按子串匹配，可能命中 `_J10-1` 等部门后缀）。
- 每组用**完整分组键**调用 `contacts_store.resolve_lists(factory, global_to)` 取名单；未配置时自然回退全局收件人。
- 返回 `{factory, title, configured, recipients: {to, cc, source}, files, high_count}`。
- 同一组内文件保持时间排序。

`resolve_priority(file, rules, manual_map)`：

- 手动值优先（`high`/`normal`/`low`），原因“手动标记”。
- 已发送且仍在根目录 → `low`，原因“已发送待归档”。
- 未发送且 `age_hours >= high_after_hours` → `high`，原因“逾期待发”。
- 其余 → `normal`，原因“正常待发”。
- 已归档 → `low`，原因“已归档”。

`overview(semi_folder, rules, include_expired=None)`：

- 调 `scan`，过滤 `expired`（默认排除），返回：
  - `stats`（口径固定，避免前端猜）：
    - `pending_count`：根目录待发送 Excel 总数（含已发送但仍留在根目录的低优先级文件）；
    - `unsent_count`：其中尚未发送的数量；
    - `high_count`：有效优先级为 `high` 的数量；
    - `archived_count`：`YYYY-MM` 子目录内归档 Excel 总数（含过期）；
    - `expired_count` / `expired_size`：其中被逻辑清理的数量/字节数；
    - `visible_archived_count = archived_count - expired_count`；
    - `total_pending_size`：根目录待发送文件总字节数。
  - `groups`（待发送分组）；
  - `archived_months`: `[{month, count, size, expired_count}]`；
  - `files`: 允许前端切换展示的扁平明细（含 `expired` 标记）；
  - `rules`、`last_organize`、`state_file`。
- 纯读取，不写状态文件。

`organize(semi_folder, rules, trigger='manual')`：

- 调 `overview`，把本次结果写入状态文件的 `last_organize`（时间、触发方式、统计）。
- 返回 `logical_cleanup: {count, size, message: '已从整理结果中排除 N 个过期归档文件（未删除）'}`。
- 不触碰 `semi_folder` 内任何文件。

`set_priority(semi_folder, rel_path, priority)`：

- `priority` 必须是 `high|normal|low`。
- `rel_path` 规范化：拼接后必须位于 `semi_folder` 内（`commonpath` 校验）、必须是 Excel、必须存在；否则返回结构化错误。
- 写入状态文件 `manual_priorities[rel_path] = {priority, updated_at}`。
- `set_priority(..., 'auto')` 可清除手动标记。

状态文件 `data/pre_send_state.json`：

```json
{
  "version": 1,
  "manual_priorities": {
    "J6-1加硬...xlsx": {"priority": "high", "updated_at": "2026-12-12 10:00:00"}
  },
  "last_organize": {
    "at": "2026-12-12 10:00:00",
    "trigger": "manual",
    "stats": {"pending_count": 5, "expired_count": 2}
  }
}
```

- 读失败/坏 JSON → 返回空状态，不抛异常。
- 写入：进程内 `RLock` + 临时文件 + `os.replace`，与 `sent_store` 一致。

### 6.2 `app.py` 改动

- `DEFAULT_CONFIG` 增加 `pre_send: {...DEFAULTS}`。
- `load_config()` / 保存配置时增加 `normalize_pre_send()`（合并默认值、类型归一化），确保旧 `config.json` 无该字段时自动补齐。
- 新增接口（均返回 JSON，内部 `try/except`，失败记 `audit`）：
  - `GET  /api/pre_send/overview?include_expired=0|1`
  - `POST /api/pre_send/organize`（手动触发，触发方式记 `manual`）
  - `POST /api/pre_send/priority` `{path, priority}`
  - `POST /api/pre_send/config` `{retention_days, high_after_hours, sort_order, include_archived}` → 写回 `config.json` 的 `pre_send` 段
- 审计动作名：`pre_send_overview`（仅失败时记）、`pre_send_organize`、`pre_send_priority`、`pre_send_config`。
- 不注册后台线程、不新增定时任务。
- 现有路由、`send_with_fallback`、`/api/files` 等零改动。

### 6.3 前端 `static/index.html`

在主页面现有两栏布局与“备用发送路径”卡片之间新增独立卡片：

```
┌────────────────────────────────────────────┐
│ 📬 预发送邮件夹整理                         │
│ 只读整理：不移动 / 不复制 / 不删除 / 不录入 │
│ [📬 立即整理]  保留天数[90] 逾期待发[24]h  │
│ 排序[新→旧] [x]显示已归档 [💾保存规则]      │
│ 统计：待发送 5 · 高优先级 2 · 已归档 12 ·   │
│       逻辑清理 3（未删除）                  │
│ ── 按收件人分类 ────────────────────────── │
│ ▸ J6-1  收件人 2 / 抄送 1                  │
│   fileA.xlsx  12-12 09:30  [高] [已发送]   │
│   fileB.xlsx  12-11 18:20  [普通]          │
│ ▸ 未识别厂区（全局收件人）                  │
└────────────────────────────────────────────┘
```

- 按钮：`📬 立即整理` → `POST /api/pre_send/organize`，成功后用返回结果直接渲染。
- 优先级：每个文件行提供下拉/按钮（高/普通/低/自动），点击调用 `/api/pre_send/priority` 并局部刷新。
- 规则：输入后点“保存规则”调用 `/api/pre_send/config`。
- 复用现有 `api()` / `postJson()` / `esc()` / 主题变量；不新增全局轮询。
- 页面加载时只渲染空状态（“点击立即整理”），避免自动扫描；用户手动点击后才请求。

### 6.4 帮助文档

在 `操作帮助.md` 增加“预发送邮件夹整理”一节：说明数据来源、只读保证、优先级规则、逻辑清理含义、与归档/发送的关系。

## 7. 边界与异常处理

- `semi_folder` 未配置/不存在/无权限：接口返回 `success: false` 与可读消息，不抛 500。
- 状态文件损坏：回退空状态；下次整理自动重写。
- 文件名含中文/空格/超长：正常处理；展示时前端转义。
- 路径穿越：`priority` 接口用 `os.path.commonpath` 校验且要求文件存在。
- 扫描过程中文件被删除/占用：单文件 `os.stat` 失败即跳过并计数，不中断整体。
- 大量归档文件：仅 `os.scandir` 一层递归，不做文件内容读取；指纹只算根目录待发送文件。
- 并发：状态文件读写加锁；整理接口无全局副作用。

## 8. 测试计划

新增 `tests/test_pre_send_organizer.py`（unittest + tempfile）：

1. 根目录 vs `YYYY-MM` 子目录分类正确，未知目录/非 Excel 被忽略。
2. 时间排序 `desc`/`asc` 正确。
3. 厂区前缀识别：`J6-1...`、`J6-6研发线...`、无可识别前缀。
4. 自动优先级：逾期未发送高、未逾期普通、已发送低（mock `now` 与 `sent` 集合）。
5. 手动优先级持久化并覆盖自动；`auto` 清除手动标记。
6. 保留期逻辑清理：过期归档 `expired=True` 且默认不出现；`include_expired=1` 可显示；整理前后文件名字、数量、mtime 完全不变。
7. `set_priority` 拒绝目录外路径、非 Excel、不存在文件。
8. `semi_folder` 不存在、状态文件损坏时返回结构化结果不抛异常。

新增 `tests/test_pre_send_api.py`（Flask `test_client` + mock）：

1. `GET /api/pre_send/overview` 200 且字段齐全。
2. `POST /api/pre_send/organize` 200，调用 `audit`。
3. `POST /api/pre_send/priority` 非法优先级 400、路径穿越 400、成功 200。
4. `POST /api/pre_send/config` 写入 `pre_send` 段并归一化。
5. 异常分支返回 500 JSON 且不泄漏堆栈。

新增 `tests/test_pre_send_static.py`：

- 断言 `id="preSendCard"`、`organizePreSend(`、`/api/pre_send/organize`、`/api/pre_send/priority`、`/api/pre_send/config` 存在。

回归：

- 运行 `mail_sender/tests` 全部现有测试，确认 `/api/files`、发送、路径一/二契约不变。

## 9. 已定与待定

已定（本次对话）：

- 整理对象 `semi_folder`；只读；仅逻辑清理；单独按钮手动触发；不自动定时。
- 实现路线 A。

留给实现者的小决策：

- 前端卡片的精确文案与折叠交互。
- 逾期阈值默认 24 小时、保留期默认 90 天（可在页面修改）。
- 状态文件字段命名细节（不影响接口契约）。

## 10. 设计评审结论（2026-12-12）

评审提出的 5 个歧义点，按项目既有约定处理，均不改变功能边界：

1. **分组键**：文件名前缀优先；`J6-6` 与 `J6-6研发线` 分开（沿用 `rapid_organizer._rule_group` 的研发线/生产线隔离）；`match_factory()` 只作“已配置”提示，避免子串匹配 `_J10-1` 后缀造成误分组。未配置前缀的组显示全局收件人。
2. **归档年龄**：统一用文件 `mtime`；`expired = archived and age_days > retention_days`。文件名内日期、月份目录名只用于展示，不参与判定。
3. **已发送语义**：沿用现有 `sent_store` 成功指纹集合（与 `/api/files` 的 `already_sent` 一致）。已知限制：内容完全相同的两个不同厂别文件会同时显示已发送；这是现有系统的既有语义，本功能不单独修改，后续如需按文件名区分另立需求。
4. **扫描范围**：只排除 `~$` 锁文件、`._` 文件和非 Excel；`副本`、QMS 生成文件、非 IPQC 文件照常列出。
5. **统计口径**：见 6.1 `stats` 字段定义；`archived_count` 含过期，`visible_archived_count` 为扣除过期后的可见数。
