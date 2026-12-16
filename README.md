# multi-bill-ledger

多源账单导入与个人财务管理。契约版本 0.2.0，日期 2026 年 11 月 10 日。

## Windows 快速开始：微信、支付宝账单

先确认拿到了**包含本版启动器和同步页的完整代码**（含 `tools/start_portable.py`、`contracts/examples.json`、`web/package-lock.json`）。请克隆或切换到 [`feat/auto-sync`](https://github.com/lorry-create/multi-bill-ledger/tree/feat/auto-sync) 分支；默认分支 `main` 尚未包含本版。

首次获取可用 `git clone --branch feat/auto-sync https://github.com/lorry-create/multi-bill-ledger.git`。已有该分支的本机副本时，先等当前任务结束，在原启动窗口按 Ctrl+C，再执行 `git pull --ff-only` 并重新启动。启动器每次从源码生成临时站点。启动窗口显示的 12 位代码版本应与本机 `/ready` 返回的 `instance_id` 前缀一致。仅刷新网页仍会连接原服务。

1. 在可写的本地目录解压或克隆。安装 **64 位 Python 3.13.7 或以上的 3.13 系列**（含 pip、venv 和 Python 启动器或加入 PATH）、**Node.js 22 或以上**（含 npm），首次安装需要联网。
2. 双击根目录 **`start_all.bat`**，或在 PowerShell 执行 `.\start_all.bat`。脚本会建独立虚拟环境，按 `backend/requirements.txt`、`web/package-lock.json` 安装依赖（前端用 `npm ci`），构建网页、迁移 SQLite，在本机服务就绪后打开 [同步页](http://127.0.0.1:8765/sync)。保持窗口开启，按 Ctrl+C 停止。
3. 首次注册本地账号并登录，打开「同步」选择账期。**无需先选文件或目录。** 点击采集按钮时才绑定和启动本机助手。网页版助手只领取网页发起的任务，不自动监听下载目录、不执行定时同步。核对后再确认入账。
   - **自动获取微信账单**：登录本机电脑版微信并保持桌面解锁。助手查找「微信支付」会话中覆盖所选月份的「账单流水文件」卡片，自动点击、另存并送去核对。运行时不要切换窗口。若平台尚未下发、卡片过期或日期不符，需本人先在手机微信申请该月流水；不能凭空生成微信未提供的历史账单。
   - **打开支付宝获取账单**：助手开启一个可见的专用浏览器窗口，进入支付宝官方交易记录页。若需登录、扫码或二次验证，请本人按官方提示完成。助手核对查询日期后继续下载；页面变化、账户无导出权限或无法验证日期时可能需要手动操作，不会绕过验证。

微信跨月文件须覆盖目标月，历史月份须覆盖整月，当月可截至申请日。助手会在本机临时目录筛选目标月，范围不明或该月无交易时停止上传。支付宝桌面手动获取超过 500 笔时，系统按顺序分批，每批最多 500 笔。在同步历史中逐批核对。已因超限失败且原件仍有效的桌面批次，可从「查看批次」点击「重试处理」。普通上传仍限 500 笔。

**使用条件**：在本机已解锁的 Windows 桌面运行，支付宝另需 Edge、Chrome 或 Playwright Chromium。没有可用浏览器时，停止启动器再运行 `.\start_all.bat --install-browser`，仅安装项目专用 Chromium 后启动。首次需联网安装直采依赖，若失败可在同步页重试。云端网站无法直接控制访问者电脑，不能通过一台远程服务器代替本机助手。助手通过回环地址将账单送至本机服务。仅处理本人有权使用的账单。

**文件导入是备用入口**：可以手选、拖入，或在支持的桌面浏览器中授权一个专用文件夹。默认只收新增文件，离开同步页即停止；访问非本机服务时请使用可信 HTTPS，文件会上传至该服务。

- 目录收取支持 CSV/XLSX/ZIP，微信文件名以 `微信支付账单` 开头，支付宝以 `alipay_record` 开头（不区分大小写）或包含 `支付宝`。加密 ZIP 按提示输入本次解压码，不保存密码。重复投递同账号同来源的相同内容会复用原批次。
- 本机模式仅监听 `127.0.0.1`，不使用开发目录的 `.env`、旧数据库或已有 `web/node_modules`。数据和密钥在 `runtime/portable/data/default/`，其中 `desktop/` 含按归账账号隔离的专用浏览器登录态和下载文件。**备份时同时保留 ledger.db 和 secrets.json**，勿公开或提交。换电脑重新启动不等于迁移旧账号和账本。
- 遇到端口占用：`.\start_all.bat --port 8766`。需要单独演练：`.\start_all.bat --no-browser --profile direct-acceptance --port 18766`，手动打开输出的地址。依赖安装失败请核对网络、磁盘空间和上述版本后重试；如缓存损坏，停止服务，仅重命名 `runtime/portable/.venv` 或 `runtime/portable/node_modules` 再启动，**不要删除 data**。
- 验收：`.\start_all.bat --smoke --port 18765` 用临时空库检查依赖、就绪、网页和注册验证码，运行真实 Windows 组件和合成图像 OCR 自检，并验证助手能随父进程退出，不登录支付平台、不弹浏览器，完成后自动退出。此项不等同于实机扫码成功。备用导入验收时把 [两份合成样本](fixtures/real_format_samples/) 的副本分别命名为 `微信支付账单明细_演示.csv`、`alipay_record_demo.csv`，在授权后放入空目录，期望两个待核对批次、各 6 条草稿、未确认入账 0 条。详见[导入计划和验收边界](docs/29_portable_bill_import_plan.md)。

---

**当前状态：后端契约 19 个接口已实现并测试，Vue 前端位于 [`web/`](web/README.md)。**
完整闭环可跑：上传 → 后台解析分类 → 轮询 → 回读原件 → 确认入账 → 列表筛选分页 →
纠错（可记住商户）→ 规则页停用/启用 → 月报（分类构成/日趋势/预算执行）→ 设置预算 →
导出 CSV / 中文 PDF。前端提供对应页面与交互，实际联调以最新后端为准。
截图 OCR 已接入本地 RapidOCR，并通过合成截图的真实 HTTP 上传识别验证。默认配置启用离线 OCR 与规则分类；DeepSeek 分类需要单独配置 API Key。
**仍需验证**：获授权的真实平台账单与截图、Docker/干净 Linux 实跑。目标 11 月 19 日前完成初赛核心闭环，20 日提交。

2026-11-15 需求复核：本机后端 186 项测试、19 个接口及 32 个契约快照检查通过，前端生产构建通过。已覆盖个人规则反馈闭环；支付平台账单 API 直连仍为未实现的可选项。真实样本与部署验收状态见 [验证记录](VALIDATION.md)。

## 先看接口设计

| 开发时要找的内容 | 文件 |
| --- | --- |
| 17个接口的方法、URL、参数、必填字段、请求和成功失败响应 | [前后端接口手册](docs/11_api_reference.md) |
| 每个页面调用哪个函数、怎样轮询、确认、纠错和刷新 | [页面对接说明](docs/12_page_api_integration.md) |
| 后端表结构、事务、幂等及D模块的函数输入输出 | [数据库与模块设计](docs/13_database_module_design.md) |
| 前后端共同的机器契约 | [OpenAPI](contracts/openapi.json) |
| 自动生成的字段类型与浏览器HTTP调用函数 | [TypeScript SDK](contracts/client.generated.ts) |
| 17个成功和12个失败请求响应快照 | [合成示例](contracts/examples.json) |
| 可导入Postman的逐接口请求模板 | [Postman集合](contracts/postman_collection.json) |
| 按角色开始和完成第一轮真实联调 | [首次联调操作](docs/15_first_integration_handoff.md) |
| **今天从哪开工（T00 骨架半天落地）** | [T00 骨架落地清单](docs/16_T00_scaffold_checklist.md) |
| **F 今天做什么** | [F 首日开工卡](docs/17_F_first_day_card.md) |
| **D 今天做什么** | [D 首日开工卡](docs/18_D_first_day_card.md) |
| **后端还缺什么（13 接口 + 隐蔽缺口）** | [后端差距分析](docs/19_backend_gap_analysis.md) |
| **智能模块怎么接（D 必读）/ Issue 码表（F 必读）** | [智能模块对接说明](docs/20_intelligence_contract.md) |
| **后端做完了什么（评审/交接看这份）** | [后端交付总结](docs/22_backend_delivery_summary.md) |
| **F 从这里开始写页面（含任务单 F-01~F-12）** | [前端开发文档](docs/23_frontend_development_guide.md) |

共用 Pydantic 模型由契约生成，不要手写：`python tools/gen_pydantic_models.py` 产出 `backend/app/contracts.py`，`--check` 已接入 CI 防漂移。

## 三人分工与读取顺序

全员先读AGENTS、[需求](docs/01_requirements.md)、[业务约定](docs/02_contract.md)、11接口手册和12调用顺序，再读自己的任务书。

| 人员 | 职责 | 任务书 |
| --- | --- | --- |
| 你 H | 后端、模型、数据库、统计、导出、部署和集成验收 | [队长后端](docs/03_captain_backend.md) |
| 队友 A F | 前端页面、统一SDK、交互和图表 | [前端](docs/04_frontend.md) |
| 队友 B D | 文件解析、OCR、DeepSeek和规则匹配的Python模块 | [数据与AI](docs/05_data_ai.md) |

日期、依赖、修改范围和验收在[T00至T11任务卡](docs/06_tasks_schedule.md)。先完成T00的共同模型、登录、运行环境和真实接口；页面草图、样本和纯函数可按依赖提前并行。每次让AI读整个仓库的公共约定，只完成一张当前任务卡。[开工提示词](docs/09_ai_prompts.md)已同步新版必读内容。

## 共同契约怎样保持一致

```text
OpenAPI + examples
    → 生成逐接口手册、TypeScript SDK、Postman
    → H按模型实现，F使用SDK，D返回统一DTO
    → PR检查契约、示例、生成漂移和SDK
    → 真实HTTP、浏览器闭环和部署验收
```

OpenAPI定义路径字段，02/12/13定义业务约束，examples定义独立合成快照。不要手改生成文件，也不要让后端导出覆盖设计契约来掩盖偏差。接口变更需[变更说明](docs/10_change_delivery.md)，同一PR更新受影响两端和测试。

F在T00创建web/src/api目录后，生成器会把同一份SDK同步至web/src/api/client.generated.ts，--check同时检查它。三人用同一契约版本与提交SHA，避免依赖各自旧ZIP。

## 现在可以执行的检查

```powershell
python -m pip install -r tools/requirements-contract.txt
python tools/check_contract.py --self-test
python tools/validate_examples.py --self-test
python tools/generate_contract_artifacts.py --check
```

后端（T00 起可跑）：

```bash
python -m pip install -r backend/requirements-dev.txt
python tools/check_implemented_contract.py        # 已实现接口 vs 契约，未实现的不算失败
cd backend
python -m app.migrate                              # 建表；--check 校验，--sql 导出 PG DDL
python -m app.seed_demo --username demo_a --password 你的密码
python -m unittest discover -s tests -v            # 9 项冒烟测试，不占端口
```

本地已执行 OpenAPI 标准、29 例 Schema、生成一致性、TypeScript 严格检查、9 项 fetch 替身调用测试，以及 T00 的建表/导入/9 项后端测试，结果见[检查记录](VALIDATION.md)。完整命令在 `.github/workflows/contract-check.yml`（已含契约漂移与后端冒烟两步），远端 Actions 尚未实跑。静态例子和替身不是实际业务服务，真实权限、金额事务、OCR 模型和部署仍需后续验证。

## GitHub 协作

仓库：https://github.com/lorry-create/multi-bill-ledger ，**已设为 public**，评委可直接按链接查看代码与提交历史。

T00 基线已推到 `task/T00-baseline` 分支（3 个 commit：导入契约与文档、生成共用模型并接入漂移检查、补 T00 清单与两张首日卡），**`main` 未改动**，等队友验证后再合并。

注意初赛要求是「提供仓库链接与提交历史」：public 只解决"能打开"，**提交历史必须体现三人分工**——三个人的 commit 都要真的出现在 `main` 上。按任务分支开发、PR 提交、Actions 检查、队长拉取具体 SHA 验收后合并。步骤与套餐限制见[GitHub 指南](docs/07_github_review.md)。真实账单、密钥不入 Git；[合成账本](fixtures/synthetic_ledger.json)只用于口径测试。

## 修订依据和历史

已实际读取FastAPI全栈模板、RealWorld和微软REST规范，采用逐接口示例、共同类型生成和PR契约检查，来源见[调研与修订](docs/14_research_and_contract_changes.md)。此前0.1版ZIP仅作历史，此次0.2替代开发交接内容；未把任何业务任务标记为已完成。
