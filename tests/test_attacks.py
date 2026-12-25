"""常見攻擊手法：不可繞過密碼、讀到外部檔案、注入 HTML，或被其他網站嵌入。"""
import os
import tempfile
import unittest
from base64 import b64encode
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

from singbox_sub import configs, create_app, pulls, tokens

PASSWORD = "p@ss"
TOKEN = "TOKENMARK"
XSS = "\"'><img src=x onerror=alert(1)><script>alert(1)</script>"
LEAKS = ("CONFIGMARK", "OUTSIDEMARK", TOKEN)
# 不需要後台密碼的 endpoint。新增公開路由時必須明確加進來，否則測試會失敗。
PUBLIC = {"static", "subscription.sub", "subscription.healthz", "webhook.gitea"}


def basic(credentials):
    return {"Authorization": "Basic " + b64encode(credentials).decode()}


BAD_AUTH = (
    {},
    basic(b"admin:"),
    basic(b"admin"),
    basic(b":"),
    basic(b":p@ss"),
    basic(b"Admin:p@ss"),
    basic(b"root:p@ss"),
    basic(b"admin:P@SS"),
    basic(b"admin:p@ss "),
    basic(b"admin:p@ss\0"),
    basic(b"admin:\xff\xfe"),
    {"Authorization": "Basic"},
    {"Authorization": "Basic !!!"},
    {"Authorization": "Bearer p@ss"},
    {"Authorization": 'Digest username="admin", password="wrong"'},
    {"Cf-Access-Authenticated-User-Email": "admin@example.com"},
    {"X-Forwarded-User": "admin", "X-Forwarded-For": "127.0.0.1"},
)


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.scripts = 0
        self.handlers = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.scripts += tag == "script"
        self.handlers += [name for name, _ in attrs if name == "onerror"]


class AttackTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for patcher in (
            mock.patch.object(configs, "CONFIG_DIR", self.root / "configs"),
            mock.patch.object(tokens, "TOKENS_PATH", self.root / "tokens.yaml"),
            mock.patch.object(pulls, "PULLS_PATH", self.root / "pulls.json"),
            mock.patch.dict(os.environ, {"ADMIN_PASSWORD": PASSWORD, "CONFIG_REPO_URL": ""}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        configs.save_config_text("a.json", '{"mark": "CONFIGMARK", "x": "</textarea><script>alert(1)</script>"}')
        self.outside = self.root / "outside.json"
        self.outside.write_text('{"mark": "OUTSIDEMARK"}')
        tokens.save_tokens({"users": {
            "me": {"token": TOKEN, "config": "a.json", "owner": XSS},
            "null": {"token": None, "config": "a.json"},
            "empty": {"token": "", "config": "a.json"},
            "missing": {"config": "a.json"},
            "relative": {"token": "t", "config": "../outside.json"},
            "absolute": {"token": "t", "config": str(self.outside)},
        }})
        self.app = create_app()
        self.client = self.app.test_client()

    def files(self):
        return {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def assert_no_leak(self, response, context):
        for mark in LEAKS:
            self.assertNotIn(mark, response.get_data(as_text=True), context)

    def test_every_admin_route_needs_the_password(self):
        before = self.files()
        checked = 0
        with self.app.test_request_context():
            adapter = self.app.create_url_adapter(None) or self.app.url_map.bind("localhost")
            routes = [
                (adapter.build(rule.endpoint, {name: "a.json" if name == "name" and "configs" in rule.rule else "me"
                                               for name in rule.arguments}, method=method), method)
                for rule in self.app.url_map.iter_rules() if rule.endpoint not in PUBLIC
                for method in rule.methods - {"OPTIONS"}
            ]
        for path, method in routes:
            for headers in BAD_AUTH:
                response = self.client.open(path, method=method, headers=headers)
                self.assertEqual(response.status_code, 401, (method, path, headers))
                self.assert_no_leak(response, (method, path, headers))
                checked += 1
        self.assertGreater(checked, 150)
        self.assertEqual(self.files(), before)
        # 對照組：正確的密碼可以進入。
        self.assertEqual(self.client.get("/admin", auth=("admin", PASSWORD)).status_code, 200)

    def test_bad_subscription_requests(self):
        for query in (
            "", "u=me", "u=me&t=", "u=me&t=tokenmark", "u=me&t=TOKENMAR", "u=me&t=TOKENMARK%00",
            "u=me&t[]=TOKENMARK", "u=me&t=x&t=TOKENMARK", "u=me&t=%ff", "u=me&t=%ED%B0%80",
            "u=null&t=", "u=null&t=None", "u=null&t=null", "u=empty&t=", "u=empty&t=%20",
            "u=missing&t=", "u=missing&t=None", "u=&t=", "u=__class__&t=x", "u=%00&t=",
            "u=me%0d%0aX:1&t=x", "u=" + "a" * 3000 + "&t=x",
        ):
            response = self.client.get(f"/sub?{query}")
            self.assertEqual(response.status_code, 403, query)
            self.assert_no_leak(response, query)
        self.assertEqual(self.client.get(f"/sub?u=me&t={TOKEN}").status_code, 200)

    def test_files_outside_configs_are_never_served(self):
        # 即使 tokens.yaml 被寫入外部路徑，也不可讀出。
        for user in ("relative", "absolute"):
            self.assertEqual(self.client.get(f"/sub?u={user}&t=t").status_code, 404, user)
        for path in (
            "/admin/configs/../outside.json", "/admin/configs/%2e%2e/outside.json",
            "/admin/configs/..%5coutside.json", "/admin/configs/x/../../outside.json",
            "/admin?config=../outside.json", "/admin?config=%2e%2e%2foutside.json",
            "/admin?config=..%252foutside.json", f"/admin?config={self.outside}",
            "/static/../app.py", "/static/%2e%2e/app.py", "/static/..%5capp.py",
        ):
            text = self.client.get(path, auth=("admin", PASSWORD)).get_data(as_text=True)
            self.assertNotIn("OUTSIDEMARK", text, path)
            self.assertNotIn("def create_app", text, path)
        for name in ("../outside.json", str(self.outside), "..\\outside.json", "x/../../outside.json"):
            with self.assertRaises(ValueError, msg=name):
                configs.config_path(name)

    def test_html_is_escaped(self):
        for query in ({}, {"message": XSS}, {"message": "a", "type": XSS}, {"config": XSS}):
            html = self.client.get("/admin", query_string=query, auth=("admin", PASSWORD)).get_data(as_text=True)
            page = Page(html)
            self.assertEqual((page.scripts, page.handlers), (1, []), query)

    def test_admin_cannot_be_framed_or_cached(self):
        auth = ("admin", PASSWORD)
        for response in (
            self.client.get("/admin", auth=auth),
            self.client.get("/admin"),
            self.client.get("/admin/users/me/qr", auth=auth),
            self.client.post("/admin/users/nobody/delete", auth=auth),
        ):
            self.assertEqual(response.headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(response.headers.get("Content-Security-Policy"), "frame-ancestors 'none'")
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")


if __name__ == "__main__":
    unittest.main()
