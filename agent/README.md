# bill-sync-agent（本地桌面自动同步引擎）

配合 `multi-bill-ledger` 后端使用，实现电脑端登录后自动同步支付宝月度账单与 PC 微信支付通知流水。

## 安装依赖（Windows）

```powershell
cd agent
python -m pip install -e ".[windows]"
python -m playwright install chromium
```

## 首次绑定与运行

1. 登录你的 `multi-bill-ledger` 网页版，调用 `POST /api/sync/tokens` 生成一个桌面同步令牌（`mbl_sync_...`）。
2. 将令牌安全存入 Windows 凭据管理器：

```powershell
python -m bill_sync_agent.main --bind-token mbl_sync_你的令牌 --backend-url http://127.0.0.1:8000
```

3. 启动常驻托盘同步服务（含心跳认领、每月 1 日自动拉取支付宝、每 5 分钟自动采集 PC 微信支付卡片、监听 `~/Documents/MultiBillInbox`）：

```powershell
python -m bill_sync_agent.main
```

## 常用调试命令

```powershell
# 立即执行一次支付宝上月账单同步（弹出可见浏览器供扫码登录）
python -m bill_sync_agent.main --sync-now alipay --month 2026-10

# 立即扫描一次 PC 微信「微信支付」会话卡片并自动入账
python -m bill_sync_agent.main --sync-now wechat

# 仅读取并打印当前 PC 微信「微信支付」卡片解析结果（不上传）
python -m bill_sync_agent.main --test-wechat-uia
```
