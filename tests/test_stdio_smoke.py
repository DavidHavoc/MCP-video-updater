"""End-to-end MCP stdio handshake: stdout must carry JSON-RPC only."""

import importlib.util
import json
import os
import queue
import subprocess
import sys
import threading
import time
import unittest

from social_upload_mcp import config
from support import REPO_ROOT, TempDir

EXPECTED_TOOLS = {
    "publish_youtube_short",
    "publish_instagram_reel",
    "publish_tiktok_video",
    "check_session",
    "list_accounts",
    "list_submissions",
    "get_submission",
    "doctor",
}
SUBMODULE_PRESENT = (config.DEFAULT_UPSTREAM_DIR / "uploader" / "youtube_uploader" / "main.py").is_file()
DEPS_PRESENT = all(importlib.util.find_spec(name) is not None for name in ("fastmcp", "loguru"))
TIMEOUT_SEC = 60


@unittest.skipUnless(DEPS_PRESENT and SUBMODULE_PRESENT,
                     "needs fastmcp + loguru (uv sync) and the upstream submodule checkout")
class StdioSmokeTest(unittest.TestCase):
    def test_initialize_and_list_tools(self):
        with TempDir() as tmp:
            env = dict(os.environ, SOCIAL_UPLOAD_HOME=str(tmp / "home"),
                       PYTHONPATH=str(REPO_ROOT / "src"), PYTHONUNBUFFERED="1")
            proc = subprocess.Popen(
                [sys.executable, "-m", "social_upload_mcp.server"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, text=True, bufsize=1,
            )
            lines: queue.Queue = queue.Queue()
            raw_stdout: list[str] = []

            def reader():
                for line in proc.stdout:
                    raw_stdout.append(line)
                    lines.put(line)

            threading.Thread(target=reader, daemon=True).start()
            threading.Thread(target=proc.stderr.read, daemon=True).start()

            def send(message):
                proc.stdin.write(json.dumps(message) + "\n")
                proc.stdin.flush()

            def wait_for(msg_id):
                deadline = time.monotonic() + TIMEOUT_SEC
                while time.monotonic() < deadline:
                    try:
                        line = lines.get(timeout=1)
                    except queue.Empty:
                        continue
                    message = json.loads(line)  # every stdout line must be JSON
                    self.assertEqual(message.get("jsonrpc"), "2.0")
                    if message.get("id") == msg_id:
                        return message
                self.fail(f"no response for id {msg_id}")

            try:
                send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-03-26", "capabilities": {},
                    "clientInfo": {"name": "smoke-test", "version": "0"}}})
                init = wait_for(1)
                self.assertIn("result", init)
                self.assertEqual(init["result"]["serverInfo"]["name"], "social-upload")
                send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
                listed = wait_for(2)
                names = {tool["name"] for tool in listed["result"]["tools"]}
                self.assertEqual(names, EXPECTED_TOOLS)
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            for line in raw_stdout:
                if line.strip():
                    self.assertEqual(json.loads(line).get("jsonrpc"), "2.0")


if __name__ == "__main__":
    unittest.main()
