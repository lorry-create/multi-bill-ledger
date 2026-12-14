"""桌面助手访问本机后端时不应经过系统代理。"""

import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bill_sync_agent.api_client import SyncApiClient  # noqa: E402


class HeartbeatHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        # 直连请求使用相对路径，发往代理的请求包含完整 URL。
        if self.path != "/api/sync/agent/heartbeat":
            self.send_error(502)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"pending_runs":[]}')

    def log_message(self, *args):
        pass


class AgentProxyTest(unittest.TestCase):
    def test_heartbeat_with_http_proxy(self):
        with HTTPServer(("127.0.0.1", 0), HeartbeatHandler) as server:
            url = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"HTTP_PROXY": url, "NO_PROXY": ""}):
                    client = SyncApiClient(url, "test-token", timeout=2)
                    try:
                        self.assertEqual(client.heartbeat({"wechat": "online"}), {"pending_runs": []})
                    finally:
                        client.close()
            finally:
                server.shutdown()
                thread.join()

    def test_only_loopback_bypasses_proxy(self):
        for host, trust_env in [
            ("localhost", False), ("127.0.0.2", False), ("[::1]", False),
            ("localhost.example.org", True), ("192.168.1.20", True),
        ]:
            with self.subTest(host=host), patch("httpx.Client") as http_client:
                SyncApiClient(f"http://{host}:8000", "test-token")
                self.assertIs(http_client.call_args.kwargs["trust_env"], trust_env)
