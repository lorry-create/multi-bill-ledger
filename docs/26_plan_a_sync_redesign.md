# 方案 A：纯网页零安装自动同步主路径改造设计文档

> **文档编号**：`docs/26_plan_a_sync_redesign.md`  
> **编写日期**：2026-12-13  
> **基线分支 / 提交**：`feat/auto-sync` @ `6f8b32a`  
> **受保护基线分支**：`release/contest-20261120` @ `c36fe85`（**严禁修改或强推**）

---

## 1. 文档元信息与改造目标

### 1.1 背景与核心痛点
用户反馈：他人从 GitHub 拉取本项目代码后，`/sync` 页面顶部红框中的「桌面助手未连接 / 一键启动本机助手 / 设备令牌」完全不可用，且尝试多次后出现 `设备令牌 6` 堆积、页面无清晰排障提示等问题；同时用户需要**本地运行与公网部署给他人使用**时，自动同步功能都能开箱即用。

### 1.2 核心改造目标
1. **克隆即跑（Zero Extra Deps）**：任何人 `git clone` 后只需安装 `backend/requirements.txt` 与 `web` 依赖即可 100% 跑通主同步功能，无需安装 `agent/`、无需下载 Playwright Chromium、无需配置 Windows 专属 UIA/OCR 环境。
2. **本机与公网体验一致**：以**「纯网页零安装主路径（网页目录监听 + 邮箱 IMAP 自动拉取 + 快捷拖拽上传）」**作为唯一默认主入口，本机开发环境与公网 HTTPS 生产环境使用同一套交互与后端逻辑。
3. **彻底消除首屏劝退体验**：撤掉 `/sync` 顶部红框的「桌面助手未连接 / 一键启动本机助手 / 设备令牌」主按钮组，将重型桌面自动点击助手降级收纳为底部默认折叠的「高级实验功能（仅限 Windows 本机）」，并在公网生产环境自动隐藏。

### 1.3 必须严守的架构与安全红线
- **分支保护**：严禁修改 `release/contest-20261120`；所有改动在 `feat/auto-sync` 或基于其切出的特性分支进行。
- **契约检查 20/20 GREEN**：`contracts/openapi.json` 锁定 v0.2.0 基线接口契约。所有 v2.0 扩展路由（`sync`、`mail_sync`、`accounts`、`reconciliation`、`reminders` 等）在 `backend/app/main.py` 挂载时**必须保持 `include_in_schema=False`**，确保 `python tools/check_implemented_contract.py` 20/20 通过。
- **密码安全红线**：加密 ZIP / PDF 的解压密码（`file_password`）**仅允许在 RAM 内存中解密使用**，严禁落盘、严禁入库、严禁写入 `localStorage`、严禁打印到任何日志或异常信息中。
- **脚本换行符红线**：`.gitattributes` 对 `*.bat` / `*.cmd` 强制 `eol=crlf`，任何 Windows 批处理脚本不得保存为 LF。
- **协议向后兼容**：保留既有 `POST /api/sync/agent/*` 接口与 `sync_runs` 历史数据兼容，不破坏已有导入批次与对账链路。

---

## 2. 现状问题根因汇总表

通过代码审计（基线 `feat/auto-sync` @ `6f8b32a`），当前「一键启动本机助手」不可用及多通道体验割裂的 11 条核心根因如下：

| 优先级 | 根因类别 | 精确问题与代码证据 | 影响 |
|---|---|---|---|
| **P0** | 依赖割裂 & 缺声明 | `backend/requirements.txt:1-24` 不含 `agent/pyproject.toml:10-25` 所需的 `httpx`/`apscheduler`/`keyring`/`playwright`/`watchdog`/`uiautomation`；`agent/pyproject.toml` 自身也漏写 `rapidocr-onnxruntime`；`local_agent.py:243-257` 直接拉起子进程，在 `api_client.py:13` 因缺 `httpx` 秒退抛 500。 | 新电脑克隆后点击一键启动必秒退 500 |
| **P0** | 僵尸令牌泄露 | `backend/app/services/local_agent.py:130-135` 在**依赖预检和拉起进程之前**就调用 `sync_service.create_token()` 并 `db.commit()`；第 264-276 行启动失败抛 500 后既不回滚也不吊销。 | 每点一次失败就多 1 个永久离线令牌（出现 `设备令牌 6`） |
| **P0** | 报错被抹除 & 日志不可见 | `web/src/pages/SyncCenter.vue:178` 每 3~15 秒静默轮询 `loadAll(true)` 时无条件执行 `error.value = ""`；后端 `local_agent.py:83-97` 返回了 `log_tail`，但前端从未渲染；离线态仍可点「获取账单」（`:477`）造出 15 分钟超时死任务。 | 用户只看到“未连接”，看不到崩溃原因，报错几秒后消失 |
| **P0** | 分支滞后 & 启动脚本缺迁移 | GitHub 默认分支 `origin/main` 不含自动同步代码；`start_all.bat:6-7` 硬编码优先找 `C:\pythonai\anaconda\python.exe` 且未在启动前执行 `python -m app.migrate`。 | 克隆默认分支看不到功能；双击 `start_all.bat` 空库直接报错 |
| **P1** | Vite 代理丢端口导致心跳断开 | `web/vite.config.ts:6-11` 未设 `changeOrigin: true`，`routers/sync.py:122` 取到的 `request.base_url` 为前端端口（`:5173`/`:5174`）；前端换端口/关闭或 Windows `localhost` 解析 `::1` 时，`scheduler.py:337-340` 静默吞掉心跳异常。 | 子进程活过 0.8s 后悄悄掉线，长期显示“未连接” |
| **P1** | 桌面 RPA 环境脆弱 | 微信点击（`wechat_bill_file_downloader.py:310-399,599-612`）强依赖 Windows 交互桌面、100% DPI、前台焦点、简体中文与输入法不拦截 `SendKeys`；支付宝（`alipay_playwright.py:154-245`）强依赖百兆 Chromium 与精确 DOM。 | 换一台电脑或客户端微调即卡死超时 |
| **P1** | 网页目录监听缺格式与记目录 | `BrowserWatchPanel.vue:37-41` 和 `services/sync.py:75-78,943-948` 仅允许未加密 `.csv`/`.xlsx`，不认微信/支付宝加密 `.zip` 与银行 `.pdf`；刷新不记目录；`web/src/session.ts:72-73` 对所有 415 硬编码覆盖文案，吞掉后端精确提示。 | 遇到手机导出的加密 `.zip` 或银行 `.pdf` 直接忽略 |
| **P1** | 邮箱 IMAP 缺去重/历史/Mock | `services/mail_sync.py:369-455` 无去重（反复拉取重复建批）、硬截断最近 20 封、单次 HTTP 串行拉全信、不写 `SyncRun`、默认未传 `account_id`；`MailSyncPanel.vue:173-178` 引导依赖桌面助手；Outlook 个人版基础密码指引过时；`mailSync.ts` / `reminders.ts` 缺 `isDemo` mock。 | 重复建批、历史不可见、演示模式报错、文案误导 |
| **P1** | 子进程路径与手工命令有误 | `local_agent.py:243-257` 未注入 `PYTHONPATH=str(_AGENT_DIR)`；`SyncCenter.vue:142` 复制命令未包含 `cd agent` 且仅执行 `--bind-token` 即退出，未启动守护进程。 | 按网页复制命令操作仍不生效 |
| **P2** | 生产与跨平台不可用 | `local_agent.py:76,112-118` 在 `APP_ENV=production` 直接禁用；Docker 构建上下文不含 `agent/`；`wechat_bill_file_downloader.py` 直接调用 `ctypes.windll.user32`。 | 公网部署、Docker、macOS/Linux 无法使用 |

---

## 3. 目标架构设计

改造后 `/sync` 采用**「三层零安装主路径 + 底部隔离实验区」**架构：本机与公网生产环境共用完全一致的三条主路径，不再把高失败率的桌面助手放在首屏主流程。

```mermaid
flowchart TD
    User["用户进入 /sync 自动同步中心"] --> MainPaths["第一屏：纯网页零安装主路径（本地 & 公网 100% 通用）"]

    MainPaths --> P1["主路径 1：网页账单目录监听\n(Chrome/Edge File System Access API)"]
    MainPaths --> P2["主路径 2：邮箱账单自动拉取\n(IMAP SSL + 内存解密)"]
    MainPaths --> P3["主路径 3：快捷拖拽 / 批量上传\n(兜底 Safari/Firefox/移动端)"]

    P1 -->|"支持 .csv / .xlsx / 加密 .zip / 银行 .pdf\nIndexedDB 记忆目录元数据"| IngestAPI["POST /api/sync/browser/ingest-file\n(支持 file_password 内存解密 & 422 密码弹窗)"]
    P2 -->|"按 Message-ID / file_digest 幂等去重\n不重复建批"| MailAPI["POST /api/sync/mail/fetch"]
    P3 -->|"直传解析与内存解密"| ImportAPI["POST /api/imports"]

    IngestAPI --> UnifiedLedger["统一写入 SyncRun 历史 + ImportBatch\n(Safe Auto-Confirm / 待核对)"]
    MailAPI --> UnifiedLedger
    ImportAPI --> UnifiedLedger

    User -->|"仅本地开发态 localAgent.available=true 可见\n(公网生产环境自动隐藏)"| ExpSection["底部默认折叠 <details>：高级实验功能\n本地桌面自动点击助手（仅限 Windows 本机）"]
    ExpSection -->|"先做依赖预检，通过后再复用/签发令牌"| LocalAgent["local_agent.py + log_tail 实时日志面板"]
```

---

## 4. Phase 1 详细改造方案（核心落地）

### 4.1 模块 1：`/sync` 页面信息架构重构

#### 涉及文件
- `web/src/pages/SyncCenter.vue`
- `web/src/components/MailSyncPanel.vue`

#### 具体改动
1. **移除顶部红框劝退按钮组**（`SyncCenter.vue:372-416`）：
   - 删除主头部常驻的「桌面助手未连接 / 一键启动本机助手 / 设备令牌」主视觉按钮组；
   - 更新页头副标题文案（`:375`）：由单方面强调桌面助手，改为：*“通过网页目录监听、邮箱自动拉取或拖拽上传快速归集微信、支付宝与银行账单。”*
   - 顶部右侧仅保留轻量操作：「刷新状态」与「手动上传账单（跳转 `/import`）」。
2. **第一屏主次重排**：
   - 按顺序呈现：**① 月度账单核查清单（`MonthlyReminderBanner`） → ② 网页账单目录监听（`BrowserWatchPanel`） → ③ 邮箱账单自动拉取（`MailSyncPanel`） → ④ 统一同步与导入历史（涵盖目录监听、邮箱拉取与桌面助手记录）**。
3. **清理跨通道矛盾文案**：
   - 删除 `MailSyncPanel.vue:173-178` 中的“微信电脑版免密码捷径（存到 Downloads 由运行中的桌面助手 3 秒抓取）”提示框，改为在 `BrowserWatchPanel.vue` 内用简明一句话引导：*“电脑版微信点击「查看详情 → 保存」后，若已授权对应目录，网页将在 3 秒内自动抓取。”*
   - 清理 `SyncCenter.vue:583` 空态中的 `MultiBillInbox` 旧目录名称，统一引导用户使用「网页账单目录监听」或「邮箱自动拉取」。
4. **折叠并隔离桌面助手实验区**：
   - 将两张桌面连接器卡片（支付宝 / 微信）、`helper-banner`、设备令牌管理弹窗入口、一键启动/停止本机助手按钮，整体收纳进页面底部默认折叠的 `<details class="experimental-desktop-section">` 中，标题为：**「高级实验功能：本地桌面自动点击助手（仅限 Windows 本机，需额外安装 agent 依赖）」**。
   - 仅当 `localAgent?.available === true`（即本机开发态）时渲染该折叠区；当 `localAgent?.available === false`（即公网生产环境）时，除非用户历史已存在有效设备令牌，否则完全隐藏。
5. **修复静默轮询清空报错 & 暴露日志 & 禁用离线死任务**：
   - **修复 `SyncCenter.vue:178`**：静默刷新 `loadAll(true)` 时**禁止无条件清空 `error.value`**，改为仅当用户主动点击刷新或手动操作成功时清空。
   - **展示 `log_tail`**：在折叠实验区内部增加可展开的「助手运行日志（最近 12 行）」代码块，直接绑定 `localAgent.log_tail`（`local_agent.py:83-97` 已返回，无需改后端接口）。
   - **禁用离线死任务**：当 `agentOnline === false` 时，禁用折叠区内两张卡片的「获取账单」按钮（`SyncCenter.vue:477` 增加 `:disabled="!item.enabled || !agentOnline"`），并提示“需先启动本机助手”。

---

### 4.2 模块 2：升级「网页账单目录监听」支持全格式 + 加密包内存解密 + 目录记忆

#### 涉及文件
- 前端：`web/src/components/BrowserWatchPanel.vue`、`web/src/api/sync.ts`、`web/src/session.ts`、新建 `web/src/utils/directoryHandleStore.ts`
- 后端：`backend/app/routers/sync.py`、`backend/app/services/sync.py`、`backend/app/sync_schemas.py`

#### 具体改动
1. **扩展前后端文件白名单（支持 `.csv` / `.xlsx` / `.zip` / `.pdf` 与银行流水）**：
   - **前端**（`BrowserWatchPanel.vue:37-41`）：放宽 `billSource(name)`：
     - `微信支付账单*`（含 `.csv`/`.xlsx`/`.zip`） → `wechat`
     - `alipay_record*` 或包含 `支付宝` 关键字的 `.csv`/`.xlsx`/`.zip` → `alipay`
     - 其他常见银行流水 `.csv`/`.xlsx`/`.pdf`/`.zip`（或勾选“识别全部账单文件”） → `bank`
   - **后端**（`routers/sync.py:238-248`、`services/sync.py:75-78,943-948`）：
     - `browser_ingest_file` 允许 `source` 为 `wechat | alipay | bank`（同时兼容现有 `wechat | alipay`）；
     - 放宽扩展名校验至 `.csv`、`.xlsx`、`.zip`、`.pdf`（大小写不敏感）。
2. **复用内存解密逻辑并支持 422 密码弹窗重提**：
   - **后端接口**：`POST /api/sync/browser/ingest-file` 新增可选表单字段：
     ```python
     file_password: Optional[str] = Form(default=None),
     account_id: Optional[str] = Form(default=None),
     ```
   - **解密处理**：在 `services/sync.py` 中直接复用 `backend/app/routers/imports.py:101-110` 与 `services/imports.py:251-341` 的内存解压与 PDF 解密函数（`unpack_zip_in_memory`、`decrypt_pdf_in_memory`），严禁将 `file_password` 写入数据库、临时文件或日志。
   - **加密报错协议**：遇到未提供密码或密码错误的加密 `.zip` / `.pdf` 时，返回标准 `422` 错误码（`ZIP_PASSWORD_REQUIRED`、`ZIP_PASSWORD_INVALID`、`PDF_PASSWORD_REQUIRED`、`PDF_PASSWORD_INVALID`）。
   - **前端密码队列**：`BrowserWatchPanel.vue` 捕获到上述 4 种 `422` 错误码时，不将该文件标为永久跳过，而是加入面板内的「待输入解压密码队列」（显示文件名 + 一次性密码输入框 + “解密上传”与“跳过”按钮）；用户输入密码后在内存中重新调用 `ingestBrowserBill` 提交，完成后立即清空密码变量，不存 `localStorage`。
3. **修复 415 错误文案被吞的问题**（`web/src/session.ts:72-73`）：
   - 检查 `errorText()` 中对 HTTP `415` 的处理：若后端 JSON 响应体已包含具体 `message`（如 `BROWSER_BILL_UNSUPPORTED`），优先透传后端 `message`，仅在无后端文案时回退到默认提示 `"文件格式暂不支持..."`。
4. **IndexedDB 持久化目录句柄（刷新一键恢复）**：
   - 新建 `web/src/utils/directoryHandleStore.ts`：使用原生 IndexedDB（键按 `userId` 隔离）保存 `FileSystemDirectoryHandle` 引用（仅保存句柄，不读存文件内容）。
   - 刷新或重新进入 `/sync` 时，若检测到上次授权的目录句柄，面板显示「上次监听目录：`<dirname>`」和「一键恢复监听」按钮；用户点击后执行 `handle.requestPermission({ mode: "read" })` 即可直接恢复 3 秒轮询，无需重新翻找文件夹。

---

### 4.3 模块 3：补齐「邮箱 IMAP 拉取」幂等去重、历史统一与 Demo 守卫

#### 涉及文件
- 后端：`backend/app/services/mail_sync.py`、`backend/app/routers/mail_sync.py`、`backend/app/mail_sync_schemas.py`、`backend/app/services/sync.py`
- 前端：`web/src/components/MailSyncPanel.vue`、`web/src/api/mailSync.ts`、`web/src/api/reminders.ts`

#### 具体改动
1. **幂等去重 & 统一写入 `SyncRun` 历史**：
   - 在 `services/mail_sync.py:372-455` 处理每个邮件附件时，先计算附件原始字节的 `SHA-256`（`file_digest`）；
   - 以 `idempotency_key = f"mail:{user_id}:{source}:{file_digest}"` 查询 `sync_runs` 表：
     - 若已存在对应成功/待核对的 `SyncRun`，则**跳过建批**，在返回结果中标记 `status = "skipped"`（激活 `mail_sync_schemas.py:70` 已预留但未使用的 `skipped` 状态）；
     - 若不存在，则创建 `ImportBatch` 并同步写入一条 `SyncRun`（`trigger_type="manual"`，关联 `batch_id` 与 `source`），使每次邮箱拉取结果都能在下方「同步与导入历史」持久查看、支持刷新后继续点「前往核对 ↗」。
   - 支持无密码先拉取未加密账单，后续补填密码重拉时，已导入的未加密附件会被自动跳过，仅处理之前解密失败的加密附件。
2. **修复截断与超时隐患**：
   - `mail_sync_schemas.py:61` 将 `MailFetchRequest.max_emails` 默认值从 `20` 提升至 `50`（上限可设 `100`），并在前端支持按“最近 7 / 30 / 90 天”自动传递合理的 `max_emails`；
   - 拉取循环中优先使用 `IMAP SEARCH`（按日期 `SINCE` + 可选发件人/主题关键词或 `BODYSTRUCTURE` 先行过滤），仅对可能含附件的邮件执行 `FETCH (RFC822)`，避免无关大邮件拖慢整次 HTTP 请求导致超时。
3. **表单体验与过时指引修正**（`MailSyncPanel.vue` & `mail_sync.py`）：
   - 修正 `mail_sync.py:71-77` 中关于 Outlook 的过时提示：明确标注“Outlook 个人账号已停用普通密码 IMAP，建议使用 QQ/163/126 邮箱或企业邮箱”；
   - 选择 `custom` 邮箱服务商时，在 `MailSyncPanel.vue:219-222` 补全 `imap_port`（默认 `993`）与 `folder`（默认 `INBOX`）输入框；
   - 已保存配置时回填 `email_address` 展示，修改配置允许保留原授权码不强制重输（仅变更授权码时重新输入）。
4. **可选绑定银行账户 & 补齐 Demo 守卫**：
   - `MailSyncPanel.vue` 增加可选“关联银行账户（仅银行账单生效）”下拉框并传给 `account_id`；
   - 在 `web/src/api/mailSync.ts` 和 `web/src/api/reminders.ts` 补齐 `isDemo` 分支 mock 返回，确保演示模式访问 `/sync` 零报错。

---

### 4.4 模块 4：`git clone` 首次运行链路修复 & 实验性桌面助手止血

#### 涉及文件
- `start_all.bat`
- `README.md`
- `web/vite.config.ts`
- `backend/app/services/local_agent.py`
- `backend/app/routers/sync.py`
- `agent/pyproject.toml`
- `agent/bill_sync_agent/collectors/wechat_bill_file_downloader.py`

#### 具体改动
1. **重构 `start_all.bat`（通用化 + 自动迁移，保持纯 ASCII + CRLF）**：
   - 移除 `C:\pythonai\anaconda\python.exe` 的硬编码优先逻辑；
   - 按通用顺序自动探测 Python 解释器：`.venv\Scripts\python.exe` → `venv\Scripts\python.exe` → `backend\.venv\Scripts\python.exe` → 系统 `python`；
   - 启动后端前自动运行 `"%PYTHON_EXE%" -m app.migrate`（幂等操作，新克隆空库自动初始化 16 张表，老库零副作用）；
   - 如检测到缺少 `web\node_modules`，给出明确提示并 `pause` 而不是闪退。
2. **更新 `README.md` 与分支发布说明**：
   - 在根目录 `README.md` 顶部补充清晰的「新环境 3 步克隆启动」指引（安装 `backend/requirements.txt` + `web` 依赖 → `python -m app.migrate` → 运行前后端 / Windows 双击 `start_all.bat`）；
   - 明确写明“自动同步主功能（网页目录监听 + 邮箱拉取）零额外依赖”，仅需实验性桌面点击才按 `agent/README.md` 安装可选依赖；
   - 提示仓库维护者：Phase 1 验收通过后需将 `feat/auto-sync` 合并回默认分支 `main`（或将默认分支更新），确保他人默认 `git clone` 即可获得完整功能（同时保持 `release/contest-20261120` 不动）。
3. **修复 `vite.config.ts` 与 `routers/sync.py` 后端地址传递**：
   - `web/vite.config.ts:6-11` 为 `/api` 和 `/health` 代理补上 `changeOrigin: true`；
   - `backend/app/routers/sync.py:122` 在本机拉起子进程时，优先构造后端自身真实监听地址（如通过 `APP_HOST`/`APP_PORT` 或纠正 Vite 开发端口 `5173`/`5174` 为后端 `8000`），避免把前端开发服端口传给桌面助手导致心跳失联。
4. **实验性 `local_agent.py` 依赖预检与零令牌泄露止血**：
   - 在 `backend/app/services/local_agent.py:130` 调用 `sync_service.create_token()` **之前**，先用 `importlib.util.find_spec(...)` 检查必需包（`httpx`、`apscheduler`、`watchdog` 等）：
     - 若缺失，直接返回 `422 LOCAL_AGENT_DEPS_MISSING`，附带精准安装命令 `pip install -e ./agent`，**绝不创建任何新令牌**；
   - 若启动子进程（`0.8s` 检查）失败抛 `500`，在 `except` 中自动吊销本次新建的临时令牌；
   - 启动成功且已存在有效活跃令牌时优先复用（或覆盖绑定最新有效令牌），避免反复产生 `设备令牌 6` 堆积；
   - 拉起子进程时在 `env` 中注入 `PYTHONPATH=str(_AGENT_DIR)`，解决未 `pip install -e ./agent` 或开启 `PYTHONSAFEPATH=1` 时的导包失败；
   - 修复 `SyncCenter.vue:142` 复制命令模板，提示先进入 `agent` 目录执行并说明需先安装依赖。
5. **补齐 `agent/pyproject.toml` 缺失依赖声明**：
   - 在 `agent/pyproject.toml` 补充 `rapidocr-onnxruntime>=1.3`（或置于 `[windows]`/`[wechat]` 可选组），并更新 `wechat_bill_file_downloader.py:681` 缺失依赖报错文案，包含 `rapidocr-onnxruntime`。

---

## 5. Phase 2 可选增强路线（明确边界，不阻塞 Phase 1）

在 Phase 1 让所有克隆用户与公网用户稳定用上方案 A 后，按需推进以下增强项：

1. **邮箱 IMAP 后台定时轮询**：
   - 将 `MailSyncConfig.enabled == True` 接入 `backend/app/worker_main.py` 的租约式后台任务，按配置周期自动拉取新邮件；遇到加密 ZIP 自动生成站内提醒（`reminders`）引导用户进页面输入 6 位密码一键入账。
2. **全局多文件智能拖拽上传**：
   - 增强 `web/src/pages/ImportUpload.vue` 及 `/sync` 快捷拖放区，支持一次拖入多个 `.csv`/`.xlsx`/`.zip`/`.pdf`，按文件名和表头自动识别微信/支付宝/银行平台，优化 Firefox / Safari / 移动端体验。
3. **长期代码结构收拢评估**：
   - 观察用户使用反馈：若纯网页目录监听 + 邮箱拉取已能满足 95% 场景，可后续将 `agent/` 迁至 `extras/desktop-agent/`，进一步瘦身主仓库；若仍需公网用户自动点 PC 微信，再评估是否单独提供带 `127.0.0.1` 本地控制服务与 `guizhang://` 协议的打包 `.exe`。

---

## 6. 数据库迁移与兼容性说明

- **Phase 1 零表结构破坏设计**：
  - 浏览器目录监听全格式（`.zip`/`.pdf`）与邮箱 IMAP 幂等去重均**直接复用现有的 `sync_runs.idempotency_key` 与 `import_batches` 表结构**，无需破坏现有 SQLite / PostgreSQL 表结构。
  - 若后续需要记录 `mail_sync_configs.last_synced_uid` 或 `SyncRun` 扩展元信息，必须遵循 `backend/app/migrate.py` 既有的幂等 `ALTER TABLE` 规范（以 `009` 序号递增，支持老库无缝升级，`python -m app.migrate --check` 保持通过）。
- **既有数据清理建议**：
  - 本地开发库若已因历史失败堆积多个离线设备令牌（如 `设备令牌 6`），可在页面折叠区的令牌弹窗手动吊销旧令牌，不影响任何历史账单与批次数据。

---

## 7. 逐项测试计划与验收标准（Checklist）

### 7.1 自动化测试（改造后必须全部通过）
1. **后端新增单元测试**（建议新增至 `backend/tests/test_t08_zip_and_mail_sync.py` 与 `test_sync_api.py`）：
   - `POST /api/sync/browser/ingest-file` 支持 `.zip` / `.pdf` 及 `source=bank`，传入正确 `file_password` 成功内存解密入库，且数据库/日志无密码残留；
   - 传入加密 `.zip` / `.pdf` 但缺密码或密码错误时，精确返回 `422`（`ZIP_PASSWORD_REQUIRED` / `ZIP_PASSWORD_INVALID` / `PDF_PASSWORD_REQUIRED` / `PDF_PASSWORD_INVALID`）；
   - `fetch_bills_from_mail` 连续拉取同一封含附件邮件两次，第 2 次精确返回 `skipped` 且不重复创建 `ImportBatch`，同时能在 `GET /api/sync/runs` 查到对应 `SyncRun` 记录；
   - `local_agent_manager.bind_and_start` 在模拟缺少 `httpx` 时返回 `422 LOCAL_AGENT_DEPS_MISSING`，且数据库 `sync_tokens` 数量 **+0（零令牌泄露）**。
2. **全量回归与契约门禁**：
   - `C:\pythonai\anaconda\python.exe -m app.migrate --check` → **OK**
   - `C:\pythonai\anaconda\python.exe -m unittest discover -s tests -v` → **全部 PASS**
   - `C:\pythonai\anaconda\python.exe tools/check_implemented_contract.py` → **20/20 GREEN**
   - `agent/` 下 `python -m unittest discover -s tests -v` → **全部 PASS**
   - `web/` 下 `npm run build` → **0 错误**

### 7.2 模拟“新电脑干净 `git clone`”人工验收清单
- [ ] 使用一个仅安装了 `backend/requirements.txt`（**未安装 `agent/`**）的干净虚拟环境启动前后端；
- [ ] 首次双击 `start_all.bat`，能够自动找到虚拟环境、自动建库迁移并正常打开 `/sync`；
- [ ] 进入 `/sync` 第一屏无红色错误横幅、无强推桌面助手按钮；
- [ ] 在 Chrome/Edge 点击「选择目录并监听」，向目录放入微信明文 `.xlsx` 与加密 `.zip`：明文 3 秒内自动入账，加密 `.zip` 弹出密码框输入后成功解密入账；刷新页面可一键恢复目录监听；
- [ ] 在 Demo 演示模式下进入 `/sync`，所有面板（含邮箱拉取与月度提醒）正常渲染、控制台无 401/500 报错；
- [ ] 展开底部「高级实验功能」点击启动助手，在未装 `agent` 依赖时给出清晰的 `pip install -e ./agent` 指引，且「设备令牌」计数保持为 `0` 不泄露。

---

## 8. 建议实施排期与并行任务拆分

改造可拆为 **4 个互不冲突文件边界的任务包**，支持多 Agent 并行推进（预计总工时 1.5~2 天）：

| 任务包 | 负责范围 | 修改文件边界 | 验收交付物 |
|---|---|---|---|
| **T1：后端网页监听全格式解密 + IMAP 去重** | 放宽 `/browser/ingest-file` 格式与内存密码解密；IMAP 幂等去重写 `SyncRun` 与 Outlook/超时优化 | `backend/app/routers/sync.py`、`services/sync.py`、`sync_schemas.py`、`services/mail_sync.py`、`mail_sync_schemas.py`、`tests/test_t08_*.py` | 单测覆盖加密 ZIP/PDF 422 与正常解密、IMAP 幂等 `skipped` |
| **T2：后端 `local_agent` 止血 + 启动链路修复** | 依赖预检防令牌泄露、`PYTHONPATH` 注入、Vite `changeOrigin`、通用 `start_all.bat`、补 `agent/pyproject.toml` 与 `README.md` | `backend/app/services/local_agent.py`、`web/vite.config.ts`、`start_all.bat`、`agent/pyproject.toml`、`wechat_bill_file_downloader.py`、`README.md` | 缺依赖时返回 422 且令牌零增长；干净目录双击 `.bat` 自动建表启动 |
| **T3：前端 `/sync` 重构 + `BrowserWatchPanel` 升级** | 首屏去红框主次重排、折叠实验区与 `log_tail` 渲染、IndexedDB 记目录、加密文件密码队列、Demo mock 补齐、`session.ts` 415 修复 | `web/src/pages/SyncCenter.vue`、`components/BrowserWatchPanel.vue`、`components/MailSyncPanel.vue`、`api/sync.ts`、`api/mailSync.ts`、`api/reminders.ts`、`session.ts`、新建 `utils/directoryHandleStore.ts` | `npm run build` 0 错误；首屏仅展示零安装主路径 |
| **T4：全量回归与契约门禁验收** | 跑通后端单测、契约校验、Agent 单测、前端构建及干净环境联调 Checklist | 只读运行测试与修复集成细节 | `check_implemented_contract.py` 20/20 GREEN + 全部单测 PASS |
