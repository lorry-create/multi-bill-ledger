"""Windows 一键本地模式。仅用标准库引导；应用、前端构建和数据与开发环境分开。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime" / "portable"
VENV = RUNTIME / ".venv"
PYTHON = VENV / "Scripts" / "python.exe"
WEB = ROOT / "web"
HOST = "127.0.0.1"


def clean_env() -> dict[str, str]:
    # 不向 pip/npm、前端构建或服务传递开发环境中的数据库地址、API 密钥或 Mock 配置。
    keep = {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "HOMEDRIVE",
        "HOMEPATH", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROCESSOR_ARCHITECTURE",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in keep} | {
        "PIP_CONFIG_FILE": os.devnull, "PYTHONNOUSERSITE": "1", "PYTHONUTF8": "1",
        "PLAYWRIGHT_BROWSERS_PATH": str(RUNTIME / "browsers"),
        "NPM_CONFIG_USERCONFIG": str(RUNTIME / "empty.npmrc"), "VITE_USE_MOCK": "false",
    }


ASSISTANT_ENV_NAMES = frozenset({
    "ASSISTANT_DEEPSEEK_ENABLED", "ASSISTANT_DEEPSEEK_API_KEY", "ASSISTANT_DEEPSEEK_MODEL",
})


def assistant_api_env(smoke: bool) -> dict[str, str]:
    # Read only these literal dotenv settings; never evaluate/interpolate or forward other variables.
    # Only Uvicorn receives the result. Smoke does not open the real configuration file.
    if smoke:
        return {}
    values: dict[str, str] = {}
    dotenv = ROOT / ".env"
    try:
        if dotenv.is_file() and not dotenv.is_symlink():
            with dotenv.open(encoding="utf-8-sig") as stream:
                for line in stream:
                    name, sep, raw = line.partition("=")
                    name = name.strip().removeprefix("export ").strip()
                    if not sep or name not in ASSISTANT_ENV_NAMES:
                        continue
                    raw = raw.strip()
                    if raw.startswith(("'", '"')):
                        quote = raw[0]
                        value, close, tail = raw[1:].partition(quote)
                        if not close or (tail.strip() and not tail.lstrip().startswith("#")):
                            raise ValueError("invalid quoted value")
                    else:
                        value = re.split(r"\s+#", raw, maxsplit=1)[0].rstrip()
                        if value.startswith("#"):
                            value = ""
                    if "\x00" in value:
                        raise ValueError("invalid value")
                    values[name] = value
    except (OSError, ValueError):
        # Never print file content, malformed assignments, or their values.
        raise RuntimeError("无法读取项目 .env 中的助手配置：请使用 UTF-8 并检查引号。") from None
    return values | {name: os.environ[name] for name in ASSISTANT_ENV_NAMES if name in os.environ}


def install(env: dict[str, str]) -> str:
    node, npm = shutil.which("node.exe"), shutil.which("npm.cmd")
    if not node or not npm:
        raise RuntimeError("请安装 Node.js 22（含 npm），重新打开终端后重试。")
    version = subprocess.check_output([node, "-v"], env=env, text=True).strip()
    if int(version.lstrip("v").split(".")[0]) < 22:
        raise RuntimeError(f"当前 Node.js {version}，需要 Node.js 22 或更新版本。")
    print(f"Python {sys.version.split()[0]} / Node.js {version}")

    if not PYTHON.is_file():
        print("[1/4] 创建私有 Python 环境…")
        subprocess.run([sys.executable, "-I", "-m", "venv", VENV], env=env, check=True)
    requirements = ROOT / "backend" / "requirements.txt"
    stamp = VENV / "installed.sha256"
    digest = hashlib.sha256(requirements.read_bytes()).hexdigest()
    if not stamp.is_file() or stamp.read_text() != digest:
        print("[1/4] 安装后端依赖（首次需联网）…")
        subprocess.run(
            [PYTHON, "-I", "-m", "pip", "--disable-pip-version-check",
             "install", "-r", requirements], env=env, check=True,
        )
        subprocess.run([PYTHON, "-I", "-m", "pip", "check"], env=env, check=True)
        stamp.write_text(digest)

    direct = ROOT / "agent" / "requirements-direct.txt"
    stamp = VENV / "direct.sha256"
    digest = hashlib.sha256(direct.read_bytes()).hexdigest()
    if not stamp.is_file() or stamp.read_text() != digest:
        print("[1/4] 安装网页直采依赖（不启动微信或浏览器）…")
        try:
            subprocess.run(
                [PYTHON, "-I", "-m", "pip", "--disable-pip-version-check",
                 "install", "-r", direct], env=env, check=True,
            )
            subprocess.run([PYTHON, "-I", "-m", "pip", "check"], env=env, check=True)
            stamp.write_text(digest)
        except subprocess.CalledProcessError:
            print("[警告] 桌面依赖安装失败。可在同步页重试安装；仍可导入已下载的文件。")

    packages = [WEB / "package.json", WEB / "package-lock.json"]
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in packages)).hexdigest()
    stamp = RUNTIME / "node_modules" / "installed.sha256"
    if not stamp.is_file() or stamp.read_text() != digest:
        print("[2/4] 按锁文件安装前端依赖（首次需联网）…")
        for path in packages:
            shutil.copyfile(path, RUNTIME / path.name)
        subprocess.run(
            [npm, "ci", "--no-fund", "--no-audit"], cwd=RUNTIME, env=env, check=True,
        )
        stamp.write_text(digest)
    return npm


def source_files() -> list[Path]:
    # 即使禁用演示模式，vue-tsc 也需要检查 mock.ts 引用的合成契约样例。
    paths = [Path("contracts/examples.json"), Path("agent/requirements-direct.txt")]
    # The assistant loads this public resource at import time. Keep the allowlist exact:
    # runtime configuration and other JSON files must not be staged.
    if (ROOT / "backend/app/assistant/knowledge.py").is_file():
        catalog = Path("backend/app/assistant/kb/catalog.json")
        src = ROOT / catalog
        if not src.is_file() or src.resolve() != ROOT.resolve() / catalog:
            raise RuntimeError(f"助手知识库文件缺失或不是项目内的普通文件：{catalog.as_posix()}。请恢复源码文件后重试。")
        paths.append(catalog)
    paths.extend(Path("web") / name for name in ("index.html", "package.json", "vite.config.ts", "tsconfig.json"))
    for folder, extensions in (
        ("agent/bill_sync_agent", {".py"}),
        ("backend/app", {".py"}),
        ("web/src", {".vue", ".ts", ".css", ".js", ".svg", ".json"}),
        ("web/public", {".svg", ".ico", ".png", ".webp", ".woff", ".woff2"}),
    ):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix.lower() not in extensions or path.name.startswith(".env"):
                continue
            if path.is_file() and not path.is_symlink():
                paths.append(path.relative_to(ROOT))
    return sorted(paths)


def code_version(folder: Path, paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.as_posix().encode("utf-8"))
        digest.update(hashlib.sha256((folder / path).read_bytes()).digest())
    digest.update((WEB / "package-lock.json").read_bytes())
    return digest.hexdigest()[:12]


def stage(site: Path, npm: str, env: dict[str, str]) -> str:
    # 只复制代码和公开资源。构建从上级 runtime/portable 解析 node_modules。
    print("[3/4] 正在检查类型并构建本地网页…")
    paths = source_files()
    for path in paths:
        dest = site / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, dest)
    build_id = code_version(site, paths)
    print(f"本次运行的代码版本：{build_id}")
    subprocess.run([npm, "run", "build"], cwd=site / "web", env=env, check=True)
    return build_id


def instance_prefix(data: Path, build_id: str) -> str:
    # 路径指纹用于区分同一电脑上的其他副本和 profile，避免打开错账本。
    profile_id = hashlib.sha256(os.fsencode(os.path.normcase(str(data.resolve())))).hexdigest()[:16]
    return f"{build_id}-{profile_id}-"


def reopen_running(args, data: Path) -> bool:
    if args.smoke or args.install_browser:
        return False
    url = f"http://{HOST}:{args.port}/sync"
    ready_url = f"http://{HOST}:{args.port}/ready"
    http = build_opener(ProxyHandler({}))
    try:
        with http.open(ready_url, timeout=2) as response:
            if response.geturl() != ready_url:
                return False
            ready = json.loads(response.read(4096))
        if not isinstance(ready, dict) or ready.get("status") != "ready" or ready.get("db") != "ok" or not ready.get("worker_embedded"):
            return False
        prefix = instance_prefix(data, code_version(ROOT, source_files()))
        if not re.fullmatch(re.escape(prefix) + r"[0-9a-f]{16}", str(ready.get("instance_id", ""))):
            return False
    except (OSError, ValueError):
        return False
    print(f"当前账本和版本已在运行：{url}")
    if not args.no_browser:
        os.startfile(url)
    return True


def local_keys(data: Path) -> dict[str, str]:
    data.mkdir(parents=True, exist_ok=True)
    path = data / "secrets.json"
    if not path.exists() and not (data / "ledger.db").exists():
        with path.open("x", encoding="utf-8") as f:
            json.dump({"SESSION_SECRET": secrets.token_urlsafe(48),
                       "DATA_ENCRYPTION_KEY": secrets.token_hex(32)}, f)
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
        keys = {k: values[k] for k in ("SESSION_SECRET", "DATA_ENCRYPTION_KEY")}
        if all(isinstance(s, str) and len(s) >= 32 for s in keys.values()):
            return keys
    except (OSError, KeyError, ValueError, TypeError):
        pass
    raise RuntimeError(f"本地密钥缺失或损坏。请从该账本的备份恢复 {path}，不要删除或覆盖原数据库。")


def wait_ready(process, url: str, instance: str, smoke: bool) -> None:
    http = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("服务已退出，请检查上面的错误信息和端口占用。")
        try:
            with http.open(url + "/ready", timeout=2) as response:
                ready = json.load(response)
        except OSError:
            time.sleep(0.25)
            continue
        if not (ready.get("instance_id") == instance and ready.get("status") == "ready"
                and ready.get("db") == "ok" and ready.get("worker_embedded")):
            raise RuntimeError("响应与新启动的实例不符，请更换端口重试。")
        with http.open(url + "/sync", timeout=5) as response:
            if b"/assets/" not in response.read():
                raise RuntimeError("同步页面未构建成功，请检查 npm 构建日志。")
        if smoke:
            for brand in ("wechat", "alipay"):
                with http.open(f"{url}/brands/{brand}.svg", timeout=5) as response:
                    if response.headers.get_content_type() != "image/svg+xml" or b"<svg" not in response.read(1024):
                        raise RuntimeError(f"品牌图标加载失败：{brand}")
            try:
                with http.open(url + "/brands/missing.svg", timeout=5):
                    raise RuntimeError("缺失的图标被错误地返回为网页。")
            except HTTPError as error:
                if error.code != 404:
                    raise
            with http.open(url + "/api/auth/captcha?purpose=register", timeout=5) as response:
                if not json.load(response).get("image", "").startswith("data:image/"):
                    raise RuntimeError("注册验证码加载失败。")
        return
    raise RuntimeError("服务 60 秒内未就绪，请检查启动日志。")


def serve(site: Path, data: Path, port: int, env: dict[str, str], args, build_id: str) -> None:
    print("[4/4] 初始化 SQLite 并启动本机服务…")
    url = f"http://{HOST}:{port}"
    env = env | local_keys(data) | {
        "PYTHONPATH": str(site / "agent"), "MBL_WEB_AGENT_ROOT": str(data / "desktop"),
        "APP_PORT": str(port), "APP_ENV": "portable", "CORS_ORIGINS": url,
        "INSTANCE_ID": instance_prefix(data, build_id) + secrets.token_hex(8),
        "DATABASE_URL": "sqlite+pysqlite:///" + (data / "ledger.db").as_posix(),
        "SERVE_WEB_DIST": "1", "IMPORT_WORKER_ENABLED": "1",
    }
    backend = site / "backend"
    if args.smoke:
        subprocess.run(
            [PYTHON, "-m", "bill_sync_agent.main", "--check-direct"],
            cwd=backend, env=env, check=True,
        )
    subprocess.run([PYTHON, "-m", "app.migrate"], cwd=backend, env=env, check=True)
    assistant_env = assistant_api_env(args.smoke)
    if not args.smoke and assistant_env.get("ASSISTANT_DEEPSEEK_ENABLED", "").strip().lower() in {"1", "true"}:
        print("[助手] 已加载 DeepSeek 配置（尚未验证服务连接）。" if
              assistant_env.get("ASSISTANT_DEEPSEEK_API_KEY", "").strip() else
              "[助手] DeepSeek 已开启，但没有配置 Key；将使用本地回答。")
    proc = subprocess.Popen(
        [PYTHON, "-m", "uvicorn", "app.main:app", "--host", HOST, "--port", str(port)],
        cwd=backend, env=env | assistant_env,
    )
    try:
        wait_ready(proc, url, env["INSTANCE_ID"], args.smoke)
        if args.smoke:
            print("SMOKE OK: /ready + SQLite + worker + /sync + brand SVG/404 + registration captcha")
            return
        print(f"归账已就绪：{url}/sync\n数据目录：{data}\n保持窗口开启，按 Ctrl+C 停止。")
        if not args.no_browser:
            os.startfile(url + "/sync")
        if proc.wait():
            raise RuntimeError("服务异常退出，请检查上方日志。")
    except KeyboardInterrupt:
        # Ctrl+C 同样传给子进程，优先等待 Uvicorn 正常关闭。
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            pass
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def main() -> None:
    parser = argparse.ArgumentParser(description="归账本机启动器")
    parser.add_argument("--port", type=int, default=8765, help="仅监听 127.0.0.1，默认 8765")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--install-browser", action="store_true", help="下载项目私有 Chromium 后启动")
    parser.add_argument("--smoke", action="store_true", help="临时空数据库，就绪检查后退出")
    parser.add_argument("--profile", default="default", help="独立数据目录名（英文、数字、-、_）")
    args = parser.parse_args()
    if not (3, 13, 7) <= sys.version_info < (3, 14):
        parser.error("需要 Python 3.13.7 或更高的 3.13 系列版本。")
    if not 1024 <= args.port <= 65535 or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", args.profile):
        parser.error("端口范围 1024–65535；profile 限 1–48 个英文字符、数字、- 或 _。")
    data = RUNTIME / "data" / args.profile
    with socket.socket() as sock:
        try:
            sock.bind((HOST, args.port))
        except OSError as e:
            if reopen_running(args, data):
                return
            raise RuntimeError(
                f"端口 {args.port} 正在使用。更新代码后请先等任务完成，再到原启动窗口按 Ctrl+C 停止旧服务，"
                "重新运行 start_all.bat。若端口被其他程序使用，请用 --port 指定空闲端口。"
            ) from e
    RUNTIME.mkdir(parents=True, exist_ok=True)
    env = clean_env()
    npm = install(env)
    if args.install_browser:
        print("安装项目专用可见 Chromium，首次下载需要联网…")
        subprocess.run(
            [PYTHON, "-I", "-m", "playwright", "install", "chromium"], env=env, check=True,
        )
    with tempfile.TemporaryDirectory(prefix="site-", dir=RUNTIME) as folder:
        site = Path(folder)
        build_id = stage(site, npm, env)
        if args.smoke:
            data = site / "temporary-data"
        serve(site, data, args.port, env, args, build_id)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[错误] {exc}\n请检查网络、依赖与目录写权限。恢复步骤见 README.md。", file=sys.stderr)
        sys.exit(1)
