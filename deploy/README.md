# 归账 Web：单机 Linux 部署

在 Linux 仓库根目录运行，宿主只需 Docker Engine（建议 28 或更高）、Compose 插件（2.24 或更高）和系统 shell 工具；不需要安装 Python、Node 或 PostgreSQL。冷构建需要能访问镜像及包仓库。

```sh
sh deploy/init-env.sh
docker compose --env-file .env.deploy up -d --build --wait
docker compose --env-file .env.deploy ps -a
curl --fail http://127.0.0.1:8080/health
```

- 初始化脚本随机生成三个独立密钥，文件权限为 0600，且不会覆盖已有文件或改动 `.env`。不要提交该文件、记录命令输出内的密钥或直接打印完整 Compose 配置；检查语法用 `docker compose --env-file .env.deploy config -q`。务必单独备份数据加密密钥，不能为了修复启动问题随意重置。
- PostgreSQL 就绪后单独迁移并自检，成功后才启动 API。API 健康检查请求 **容器内** `/ready`，确认数据库及迁移版本后才启动 Web。卷保留历史账单；生产不要用 `down -v`。PDF 字体在构建时验证 TrueType 中文字形和嵌入；运行时使用同一容器字体。
- 只有 Web 映射到宿主回环地址 `127.0.0.1:8080`。若端口冲突，改 `.env.deploy` 中的 `WEB_PORT_HOST`。若 Docker 网段冲突，同时配置 `LEDGER_PROXY_SUBNET`、`LEDGER_PROXY_IP`（Web）和 `LEDGER_API_IP`（API）；两个地址必须在同一网段、彼此不同且不使用网关地址。API 仅信任 Web 的代理地址。API 与数据库不映射宿主端口。
- Web 本地入口只开放应用页面、业务 API 和最小 `/health`。`/ready`、运维指标和 API 文档不从 Web 对外公开；要排查就绪用 `docker compose --env-file .env.deploy exec api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=3).read().decode())"`。
- 公网必须先在宿主配置有有效证书的 HTTPS 入口（例如宿主 Nginx/Caddy），仅将应用域名反代至 `127.0.0.1:8080`，HTTP 强制跳转 HTTPS，保留真实 Host；防火墙不开放内部端口。保留 `COOKIE_SECURE=1`。内层代理覆盖客户端提供的转发头，和宿主反代配合时不能假设应用日志/按 IP 限流拿到公网终端真实 IP；对公网访问可在外层按真实 IP 限流。仅离线、合成数据 HTTP 演示可在独立本机项目配置 `COOKIE_SECURE=0`，不可沿用至公网。
- 不会自动预置账号、账单或外部 API 凭证。真实数据只走用户授权导入。默认离线 OCR + 规则分类；验证演示不要填真实凭据。

`docker-compose.ha.yml` 是额外的 API/Worker 演练骨架，不含独立 Web 构建，也未作为本部署方案验收；不要作为生产入口使用。
