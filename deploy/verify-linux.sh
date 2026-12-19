#!/usr/bin/env bash
# Disposable Linux Docker acceptance. This is not the production deployment command.
set -euo pipefail
umask 077

if [[ "$(uname -s)" != Linux ]]; then
    echo '请在装有本机 Docker Engine 和 Compose 插件的 Linux 中执行。' >&2
    exit 2
fi
for tool in docker curl env timeout mktemp od tr; do
    command -v "$tool" >/dev/null || { printf '缺少命令：%s\n' "$tool" >&2; exit 2; }
done

repo=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
fixtures="$repo/fixtures/final_demo"
[[ -f "$fixtures/manifest.json" && -f "$repo/deploy/verify_m3_smoke.py" ]] || {
    echo '缺少仓库内的决赛合成素材或验收程序。' >&2
    exit 2
}

# Never inherit a remote context, app variables, real .env, or registry credentials.
if [[ -S /var/run/docker.sock ]]; then
    socket=/var/run/docker.sock
elif [[ -S "/run/user/$(id -u)/docker.sock" ]]; then
    socket="/run/user/$(id -u)/docker.sock"
else
    echo '没有可用的本机 Docker Unix socket。此脚本不连接远程 Docker。' >&2
    exit 2
fi

scratch=$(mktemp -d /tmp/guizhang-linux-verify.XXXXXXXX)
project="guizhang-m3-$(od -An -N8 -tx1 /dev/urandom | tr -d '[:space:]')"
envfile="$scratch/verify.env"
stage=prepare
owned=0

docker_run() {
    local duration=$1
    shift
    timeout --kill-after=10s "$duration" env -i "PATH=$PATH" "HOME=$scratch" \
        "DOCKER_CONFIG=$scratch/docker" LC_ALL=C \
        docker --host "unix://$socket" "$@"
}

compose() {
    local duration=$1
    shift
    docker_run "$duration" compose --project-directory "$repo" \
        --file "$repo/docker-compose.yml" --project-name "$project" \
        --env-file "$envfile" "$@"
}

cleanup() {
    local status=$? cleanup_status=0
    trap - EXIT INT TERM
    set +e
    if (( status != 0 )); then
        {
            printf 'Guizhang Linux test failed at stage=%s (exit=%s)\n' "$stage" "$status"
            printf '%s\n' 'Only synthetic test data was used. This summary excludes environment, DB, and service logs.'
            if (( owned )); then
                compose 15s ps -a --format '{{.Service}} {{.State}} {{.Health}} {{.ExitCode}}' 2>/dev/null
            fi
        } > "$scratch/diagnostic.txt"
    fi
    if (( owned )); then
        compose 120s down --volumes --rmi local >/dev/null 2>&1 || cleanup_status=$?
    fi
    rm -f -- "$envfile"
    rm -rf -- "$scratch/docker"
    if (( cleanup_status != 0 )); then
        printf 'Scoped cleanup incomplete (exit=%s); project=%s\n' "$cleanup_status" "$project" \
            >> "$scratch/diagnostic.txt"
        (( status != 0 )) || status=$cleanup_status
    fi
    if (( status == 0 )); then
        rmdir -- "$scratch"
    else
        printf '安全诊断：%s\n' "$scratch/diagnostic.txt" >&2
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -m 700 "$scratch/docker"
read -r a b c < <(od -An -N3 -tu1 /dev/urandom)
prefix="10.$((128 + a % 127)).$b"
host_base=$((c / 8 * 8))
random_hex() {
    local len=$1 hex
    hex=$(od -An -N "$len" -tx1 /dev/urandom | tr -d '[:space:]')
    [[ ${#hex} -eq $((len * 2)) ]] || return 1
    printf '%s' "$hex"
}
db_password=$(random_hex 24)
session_secret=$(random_hex 48)
encryption_key=$(random_hex 32)
cat > "$envfile" <<EOF
LEDGER_ENV_FILE=$envfile
POSTGRES_DB=ledger_m3_verification
POSTGRES_USER=ledger_m3_test
POSTGRES_PASSWORD=$db_password
SESSION_SECRET=$session_secret
DATA_ENCRYPTION_KEY=$encryption_key
COOKIE_SECURE=0
WEB_PORT_HOST=0
LEDGER_PROXY_SUBNET=$prefix.$host_base/29
LEDGER_PROXY_IP=$prefix.$((host_base + 2))
LEDGER_API_IP=$prefix.$((host_base + 3))
AI_PRIVATE_CLASSIFICATION_ENABLED=0
EOF
unset db_password session_secret encryption_key

stage=compose-config
docker_run 15s version --format 'Docker server {{.Server.Version}}'
if ! compose 15s version; then
    echo '需要系统级 Docker Compose 插件；验收不会读取用户 Docker 配置或插件目录。' >&2
    exit 2
fi
compose 20s config -q
label="label=com.docker.compose.project=$project"
for resource in container network volume image; do
    case "$resource" in
        container|image) existing=$(docker_run 15s "$resource" ls -aq --filter "$label") ;;
        network|volume) existing=$(docker_run 15s "$resource" ls -q --filter "$label") ;;
    esac
    [[ -z "$existing" ]] || { echo '随机测试项目发生重名，未启动或清理任何项目。' >&2; exit 2; }
done
owned=1

stage=cold-build
compose 180s pull db
compose 900s build --pull --no-cache api migrate web

stage=start-and-health
compose 240s up -d --no-build --wait --wait-timeout 180
migrate_id=$(compose 15s ps -aq migrate)
[[ -n "$migrate_id" && "$(docker_run 15s inspect --format '{{.State.ExitCode}}' "$migrate_id")" == 0 ]]
for service in api db; do
    id=$(compose 15s ps -q "$service")
    [[ -n "$id" && "$(docker_run 15s inspect --format '{{len .HostConfig.PortBindings}}' "$id")" == 0 ]]
done
web_address=$(compose 15s port web 80)
[[ "$web_address" =~ ^127\.0\.0\.1:([0-9]+)$ ]] || { echo 'Web 未限定在回环地址。' >&2; exit 1; }
[[ "${BASH_REMATCH[1]}" != 8080 && "${BASH_REMATCH[1]}" != 0 ]] || { echo '未获得独立 Web 端口。' >&2; exit 1; }
base="http://$web_address"
[[ "$(curl --disable --noproxy '*' --fail --silent --show-error --max-time 8 "$base/health")" == *'"status":"ok"'* ]]
[[ "$(curl --disable --noproxy '*' --fail --silent --show-error --max-time 8 "$base/sync")" == *'/assets/'* ]]
for path in /ready /ops/metrics /docs /redoc /openapi.json; do
    [[ "$(curl --disable --noproxy '*' --silent --show-error --max-time 8 -o /dev/null -w '%{http_code}' "$base$path")" == 404 ]]
done
printf 'PASS：Web %s，迁移已退出，数据库与 API 未发布端口；Web 入口健康，运维路径返回 404。\n' "$web_address"

stage=synthetic-http-e2e
# Copy only reviewed synthetic input via the non-root process, never mount the worktree.
fixture_target=/tmp/guizhang-m3-fixtures
compose 15s exec -T api mkdir -m 700 "$fixture_target"
for file in manifest.json 01_wechat_seed.csv 02_alipay_refund.csv 03_bank_overlap.csv \
    04_wechat_missing_year.png 05_wechat_rule_on.csv 06_wechat_rule_off.csv; do
    [[ -f "$fixtures/$file" && ! -L "$fixtures/$file" ]]
    compose 25s exec -T api sh -ec 'umask 077; cat > "$1"' sh "$fixture_target/$file" < "$fixtures/$file"
done
compose 330s exec -T -e M3_VERIFICATION_ONLY=1 -e "M3_FIXTURE_DIR=$fixture_target" \
    api python - < "$repo/deploy/verify_m3_smoke.py"
stage=complete
echo 'PASS：冷构建、真实 PostgreSQL/HTTP 合成业务、中文 PDF。仅验收本机 HTTP 容器栈，不验证公网 HTTPS、支付账号或 HA。'
