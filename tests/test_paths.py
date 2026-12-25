"""經由真正的 gunicorn 測試網址路徑：前方代理與程式對路徑的解讀不可不同。"""
import http.client
import os
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from singbox_sub import create_app

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipIf(sys.platform == "win32", "gunicorn 不支援 Windows")
class GunicornPathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            cls.port = probe.getsockname()[1]
        cls.server = subprocess.Popen(
            [sys.executable, "-m", "gunicorn", "--bind", f"127.0.0.1:{cls.port}", "--threads", "8", "main:app"],
            cwd=ROOT,
            env={**os.environ, "ADMIN_PASSWORD": "pw", "CONFIG_REPO_URL": ""},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        cls.addClassCleanup(cls.stop)
        deadline = time.monotonic() + 15
        while True:
            try:
                if cls.status("/healthz") == 200:
                    return
            except OSError:
                pass
            if cls.server.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("gunicorn 無法啟動")
            time.sleep(0.05)

    @classmethod
    def stop(cls):
        cls.server.terminate()
        cls.server.wait(10)

    @classmethod
    def status(cls, path):
        connection = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=5)
        try:
            connection.request("GET", path)
            return connection.getresponse().status
        finally:
            connection.close()

    def test_normal_paths(self):
        for path, expected in (
            ("/healthz", 200),
            ("/static/admin.css", 200),
            ("/admin", 401),
            ("/admin/users/x/qr", 401),
            ("/admin/configs/home/phone.json", 401),
            # 查詢參數裡的 %2F 是正常的，例如 config 名稱或 token。
            ("/admin?config=home%2Fphone.json", 401),
            ("/sub?u=nobody&t=a%2Fb", 403),
        ):
            self.assertEqual(self.status(path), expected, path)

    def test_encoded_slash_is_rejected(self):
        # 前兩個曾在正式環境繞過 Cloudflare Access。
        paths = {"/admin%2Fusers%2Fx%2Fqr", "/%2fadmin", "/healthz%2F", "/%2Fsub?u=a&t=b"}
        separators = ("/", "//", "%2f", "%2F", "/%2f", "%2f/", "%2F%2f", "/./", "/%2e/")
        for first in separators:
            for second in separators:
                paths.add(f"/{first}admin{second}users/x/qr")
                paths.add(f"/admin{first}users{second}x/qr")
        encoded = {path for path in paths if "%2f" in path.lower()}
        self.assertGreater(len(encoded), 100)
        for path in sorted(encoded):
            self.assertEqual(self.status(path), 404, path)

    def test_ambiguous_requests_are_rejected(self):
        # 請求走私：代理與 gunicorn 對請求長度的解讀不可不同。
        for headers, body in (
            (b"Content-Length: 6\r\nTransfer-Encoding: chunked", b"0\r\n\r\nG"),
            (b"Transfer-Encoding: xchunked", b""),
        ):
            with socket.create_connection(("127.0.0.1", self.port), 5) as connection:
                connection.sendall(b"POST /healthz HTTP/1.1\r\nHost: x\r\n" + headers + b"\r\n\r\n" + body)
                status = int(connection.recv(4096).split()[1])
            self.assertIn(status, (400, 501), headers)

    def test_only_admin_paths_reach_admin(self):
        for path in (
            "/x/../admin", "/x/%2e%2e/admin", "/static/../admin", "/ADMIN", "/admin;x", "/admin%3Fx",
            "/admin%5cusers%5cx%5cqr", "/admin%252fusers%252fx%252fqr", "/;/admin", "/admin%00", "/foo/admin",
        ):
            self.assertEqual(self.status(path), 404, path)


class DevServerPathTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"ADMIN_PASSWORD": "pw", "CONFIG_REPO_URL": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = create_app().test_client()

    def test_encoded_slash_is_rejected(self):
        for path in ("/admin%2Fusers%2Fx%2Fqr", "/%2fadmin"):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    def test_request_uri_fallback(self):
        # 只有 REQUEST_URI 的伺服器(如 uWSGI)也要擋下。
        response = self.client.get("/healthz", environ_overrides={"RAW_URI": None, "REQUEST_URI": "/admin%2Fx"})
        self.assertEqual(response.status_code, 404)

    def test_fails_closed_without_raw_uri(self):
        # 讀不到原始路徑的伺服器一律拒絕,不可讓保護靜默失效。
        response = self.client.get("/healthz", environ_overrides={"RAW_URI": None, "REQUEST_URI": None})
        self.assertEqual(response.status_code, 404)

    def test_normal_request_still_works(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)


if __name__ == "__main__":
    unittest.main()
