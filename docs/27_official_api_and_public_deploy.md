# 赛题 B 官方账单 API 直连与 15 天公网独立部署指南

## 1. 数据源官方接口可行性调研（《核心功能参考》接口优先级）

| 数据源 | 官方个人账单 API 可行性 | 调研结论 | 本系统采用策略 |
| --- | --- | --- | --- |
| **支付宝开放平台** | **支持**（沙箱 / 正式应用） | 支持以 RSA2 (`SHA256WithRSA`) 签名调用 `alipay.data.bill.accountlog.query`，直接返回结构化 JSON 账务明细 | **优先官方 JSON API 直连**（同时保留 Playwright 自动化导出与目录/邮箱监听兜底） |
| **Plaid Open Banking** | **支持**（国际 Open Banking 标准） | 免费 Sandbox 支持 `/sandbox/public_token/create` + `/transactions/sync` 增量拉取储蓄卡与信用卡 JSON 流水 | **官方 JSON API 直连**（自动保存游标，并与跨源信用卡去重引擎联动） |
| **Stripe REST API** | **支持**（Test Mode / Live） | 支持 Bearer `sk_test_...` 直连 `/v1/balance_transactions`，返回官方 `Request-Id` 与 JSON 资金流水 | **官方 JSON API 直连**（记录 `Request-Id` 凭证，支持收款/退款/手续费自动分类） |
| **微信支付** | **不支持个人端开放接口** | 微信支付 APIv3 仅面向商户号开放商户对账单，个人微信账单无 OAuth/JSON 拉取接口 | 桌面端采用 **PC 微信 RPA（查看详情→另存）** + 邮箱/网页目录监听闭环 |
| **国内商业银行** | **不支持个人开放接口** | 国内银行仅提供企业银企直联，个人网银/App 未向第三方个人应用开放接口 | 银行账单采用 **加密 PDF 内存解密解析** + **Plaid Open Banking** + **跨源信用卡去重** |

---

## 2. 三大官方 JSON API 免费密钥 2 分钟获取步骤

1. **支付宝开放平台沙箱**：
   - 登录 [支付宝开放平台沙箱控制台](https://open.alipay.com/develop/sandbox/app)，记录沙箱 `AppID` 与 RSA2 应用私钥（PKCS8）。
   - 填入 `.env` 的 `ALIPAY_OPENAPI_APP_ID` 与 `ALIPAY_OPENAPI_PRIVATE_KEY`（或在页面「自动同步 → 官方账单 JSON API 直连 → 配置凭证」加密保存）。
2. **Plaid Open Banking Sandbox**：
   - 免费注册 [Plaid Dashboard](https://dashboard.plaid.com/signup)（无需绑卡），在 Team Settings → Keys 复制 `client_id` 与 `sandbox secret`。
   - 填入 `.env` 的 `PLAID_CLIENT_ID` 与 `PLAID_SECRET`，页面点击「一键拉取 JSON 账单」会自动调用 `/sandbox/public_token/create` 建卡并增量同步信用卡/储蓄卡 JSON。
3. **Stripe Test Mode**：
   - 登录 [Stripe Dashboard](https://dashboard.stripe.com/register) 并打开右上角 **Test mode**，在 Developers → API keys 复制 `Secret key`（`sk_test_...`）。
   - 填入 `.env` 的 `STRIPE_SECRET_KEY`，即可直接拉取 `/v1/balance_transactions` JSON 流水。

> 安全纪律：所有用户保存的密钥与私钥均经 `DATA_ENCRYPTION_KEY`（AES-256-GCM）加密落库，API 响应仅返回脱敏摘要与官方 `Trace-ID / Request-ID`。

---

## 3. 15 天公网独立部署方案

### 方式一：Docker Compose 一键全栈部署（推荐，含 Nginx + PostgreSQL + 中文字体 PDF）
```bash
cp .env.example .env
# 在 .env 中填写 POSTGRES_PASSWORD、SESSION_SECRET、DATA_ENCRYPTION_KEY，
# 可选填 DEMO_SEED_USERNAME / DEMO_SEED_PASSWORD 与上述官方 API 沙箱密钥
docker compose up -d --build
```
- 访问 `http://<服务器IP>:8080` 即可打开完整前端，Nginx 自动将 `/api/`、`/health`、`/ready`、`/ops/metrics` 反代至 `api:8000`。
- `backend/Dockerfile` 已预装 `fonts-wqy-zenhei` 并配置 `PDF_FONT_PATH=/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc`，确保公网环境月度 PDF 报表中文渲染完整。

### 方式二：单端口云托管 / WorkBuddy 在线预览模式
若托管平台仅暴露单个 HTTP 端口：
1. 构建前端静态产物：`cd web && npm ci && npm run build`
2. 环境变量设置 `SERVE_WEB_DIST=1`
3. 执行 `cd backend && python -m app.migrate && uvicorn app.main:app --host 0.0.0.0 --port 8000`
   FastAPI 将同时托管 `/api/*` 与 `web/dist` 前端页面，开箱即用。
