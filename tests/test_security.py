import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from singbox_sub import configs, create_app, pulls, tokens


class SecurityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for patcher in (
            mock.patch.object(configs, "CONFIG_DIR", root / "configs"),
            mock.patch.object(tokens, "TOKENS_PATH", root / "tokens.yaml"),
            mock.patch.object(pulls, "PULLS_PATH", root / "pulls.json"),
            mock.patch.dict(os.environ, {"ADMIN_PASSWORD": "密碼"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("CONFIG_REPO_URL", "TRUSTED_PROXY_COUNT"):
            os.environ.pop(name, None)
        configs.create_config("a.json")

    def add_config(self, password="密碼", **headers):
        headers = {name.replace("_", "-"): value for name, value in headers.items()}
        return create_app().test_client().post(
            "/admin/configs/new", data={"name": "b.json"}, auth=("admin", password), headers=headers
        ).status_code

    def test_cross_site_post_is_rejected(self):
        for headers in (
            {"Sec_Fetch_Site": "cross-site"},
            {"Sec_Fetch_Site": "same-site"},
            {"Origin": "https://evil.example"},
            {"Origin": "null"},
        ):
            self.assertEqual(self.add_config(**headers), 403, headers)
        self.assertEqual(configs.list_configs(), ["a.json"])

    def test_own_page_and_tools_are_allowed(self):
        for headers in ({"Sec_Fetch_Site": "same-origin"}, {"Origin": "http://localhost"}, {}):
            self.assertEqual(self.add_config(**headers), 302, headers)

    def test_wrong_password(self):
        self.assertEqual(self.add_config(password="錯誤"), 401)

    def pull(self, forwarded, proxies=None):
        tokens.save_tokens({
            "users": {"u": {"token": "t", "config": "a.json"}},
            "ip_whitelist": ["203.0.113.5"],
            "min_pull_interval": 0,
        })
        with mock.patch.dict(os.environ, {"TRUSTED_PROXY_COUNT": proxies} if proxies else {}):
            client = create_app().test_client()
        return client.get("/sub?u=u&t=t", headers={"X-Forwarded-For": forwarded}).status_code

    def test_ip_whitelist_ignores_forged_addresses(self):
        self.assertEqual(self.pull("203.0.113.5"), 200)
        self.assertEqual(self.pull("203.0.113.5, 198.51.100.9"), 403)

    def test_trusted_proxy_count(self):
        self.assertEqual(self.pull("203.0.113.5, 10.0.0.1", "2"), 200)
        self.assertEqual(self.pull("203.0.113.5, 198.51.100.9, 10.0.0.1", "2"), 403)
        self.assertEqual(self.pull("203.0.113.5", "0"), 403)


if __name__ == "__main__":
    unittest.main()
