import html
import io
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from singbox_sub import configs, create_app, pulls, tokens


class AdminTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for patcher in (
            mock.patch.object(configs, "CONFIG_DIR", self.root / "configs"),
            mock.patch.object(tokens, "TOKENS_PATH", self.root / "tokens.yaml"),
            mock.patch.object(pulls, "PULLS_PATH", self.root / "pulls.json"),
            mock.patch.dict(pulls._windows, clear=True),
            mock.patch.dict(os.environ, {"ADMIN_PASSWORD": "pw", "CONFIG_REPO_URL": ""}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("a.json", "home/b.json"):
            configs.create_config(name)
        tokens.save_tokens({"users": {"u": {"token": "t", "config": "a.json"}}, "min_pull_interval": 0})
        self.client = create_app().test_client()

    def post(self, path, **data):
        """回傳轉址後的查詢參數。"""
        response = self.client.post(path, data=data, auth=("admin", "pw"))
        self.assertEqual(response.status_code, 302)
        return {key: value[0] for key, value in parse_qs(urlsplit(response.location).query).items()}

    def users(self):
        return tokens.load_tokens()["users"]

    def test_adding_existing_user_keeps_token(self):
        result = self.post("/admin/users", username="u", config="home/b.json", token="new")
        self.assertEqual(result["type"], "error")
        self.assertEqual(self.users()["u"], {"token": "t", "config": "a.json"})

    def test_add_user_token(self):
        self.post("/admin/users", username="typed", config="a.json", token="mine")
        self.post("/admin/users", username="auto", config="a.json")
        self.assertEqual(self.users()["typed"]["token"], "mine")
        self.assertGreater(len(self.users()["auto"]["token"]), 60)

    def test_reset_token(self):
        self.assertEqual(self.post("/admin/users/u/edit")["type"], "ok")
        self.assertNotEqual(self.users()["u"]["token"], "t")
        self.assertEqual(self.client.get("/sub?u=u&t=t").status_code, 403)
        self.assertEqual(self.post("/admin/users/nobody/edit")["type"], "error")

    def test_custom_token(self):
        self.assertEqual(self.post("/admin/users/u/edit", token="我的+token&1")["type"], "ok")
        page = self.client.get("/admin", auth=("admin", "pw")).get_data(as_text=True)
        url = html.unescape(re.search(r'data-copy-text="([^"]+)"', page)[1])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get("/sub?u=u&t=t").status_code, 403)
        for bad in ("a b", "a\tb", "x" * 257):
            self.assertEqual(self.post("/admin/users/u/edit", token=bad)["type"], "error")
        self.assertEqual(self.users()["u"]["token"], "我的+token&1")

    def test_numeric_token(self):
        self.post("/admin/users/u/edit", token="00123")
        self.assertEqual(self.client.get("/sub?u=u&t=00123").status_code, 200)

    def test_user_actions_keep_selected_config(self):
        result = self.post("/admin/users/u/config", config="home/b.json", view="home/b.json")
        self.assertEqual(result["config"], "home/b.json")
        self.assertEqual(self.users()["u"]["config"], "home/b.json")

    def test_upload_needs_confirmation_to_overwrite(self):
        result = self.post("/admin/configs/upload", file=(io.BytesIO(b'{"x": 1}'), "a.json"))
        self.assertEqual(result["type"], "error")
        self.assertEqual(configs.load_config_text("a.json"), "{}\n")
        self.post("/admin/configs/upload", file=(io.BytesIO(b'{"x": 1}'), "a.json"), overwrite="1")
        self.assertEqual(configs.load_config_text("a.json"), '{"x": 1}')

    def test_invalid_json_keeps_input(self):
        response = self.client.post("/admin/configs/a.json", data={"json_text": "{oops"}, auth=("admin", "pw"))
        self.assertEqual(response.status_code, 400)
        page = response.get_data(as_text=True)
        self.assertIn("{oops", page)
        self.assertIn(" data-unsaved ", page)

    def test_missing_config_falls_back(self):
        page = self.client.get("/admin?config=gone.json", auth=("admin", "pw")).get_data(as_text=True)
        self.assertIn("找不到 config：gone.json", page)
        self.assertIn("<h3>a.json</h3>", page)

    def test_etag(self):
        etag = self.client.get("/sub?u=u&t=t").headers["ETag"]
        self.assertEqual(self.client.get("/sub?u=u&t=t", headers={"If-None-Match": etag}).status_code, 304)
        configs.save_config_text("a.json", '{"x": 1}')
        response = self.client.get("/sub?u=u&t=t", headers={"If-None-Match": etag})
        self.assertEqual((response.status_code, response.get_data()), (200, b'{"x": 1}'))

    def test_missing_config_file_returns_404(self):
        configs.delete_config("a.json")
        self.assertEqual(self.client.get("/sub?u=u&t=t").status_code, 404)

    def pull(self, **headers):
        return self.client.get("/sub?u=u&t=t", headers=headers)

    def page(self):
        return self.client.get("/admin", auth=("admin", "pw")).get_data(as_text=True)

    def test_pull_limit_resets_when_content_changes(self):
        self.assertEqual(self.post("/admin/pull-limit", minutes="30", limit="2")["type"], "ok")
        self.assertEqual([self.pull().status_code for _ in range(3)], [200, 200, 429])
        self.assertTrue(1790 < int(self.pull().headers["Retry-After"]) <= 1801)
        self.assertEqual(self.client.get("/sub?u=u&t=wrong").status_code, 403)
        configs.save_config_text("a.json", '{"x": 1}')
        self.assertEqual(self.pull().get_data(), b'{"x": 1}')

    def test_pull_limit_window_expires(self):
        self.assertEqual(pulls.retry_after("w", "v", 0.05, 1), 0)
        self.assertGreater(pulls.retry_after("w", "v", 0.05, 1), 0)
        time.sleep(0.06)
        self.assertEqual(pulls.retry_after("w", "v", 0.05, 1), 0)

    def test_old_interval_setting_allows_several_devices(self):
        with tokens.edit_tokens() as data:
            data["min_pull_interval"] = 1800
        self.assertEqual([self.pull().status_code for _ in range(11)], [200] * 10 + [429])

    def test_invalid_pull_limit(self):
        for minutes, limit in (("x", "1"), ("nan", "1"), ("-1", "1"), ("1", "0"), ("", "")):
            self.assertEqual(self.post("/admin/pull-limit", minutes=minutes, limit=limit)["type"], "error")
        self.assertNotIn("pull_limit", tokens.load_tokens())

    def test_pull_record(self):
        self.assertIn("尚未拉取", self.page())
        self.client.get("/sub?u=u&t=wrong")
        self.assertEqual(pulls.load_pulls(), {})
        self.pull(X_Forwarded_For="203.0.113.5")
        page = self.page()
        self.assertIn("203.0.113.5", page)
        self.assertIn("<span>最新版</span>", page)
        configs.save_config_text("a.json", '{"x": 1}')
        self.assertIn("還沒拉到新版", self.page())
        self.post("/admin/users/u/delete")
        self.assertEqual(pulls.load_pulls(), {})

    def test_pull_record_failure_does_not_break_subscription(self):
        with mock.patch.object(pulls, "atomic_write_text", side_effect=OSError), self.assertLogs(pulls.logger):
            self.assertEqual(self.pull().status_code, 200)

    def test_missing_token_never_matches(self):
        with tokens.edit_tokens() as data:
            data["users"]["u"]["token"] = ""
            data["users"]["n"] = {"config": "a.json"}
        for query in ("u=u&t=", "u=u", "u=n&t=None", "u=n&t="):
            self.assertEqual(self.client.get(f"/sub?{query}").status_code, 403, query)

    def test_owner_groups(self):
        self.post("/admin/users", username="mom-phone", config="a.json", owner="媽媽", token="m")
        self.assertEqual(self.users()["mom-phone"]["owner"], "媽媽")
        page = self.page()
        self.assertLess(page.index("<h3>媽媽 "), page.index("<h3>未分類 "))
        self.assertEqual(self.post("/admin/users/mom-phone/edit", token="m", owner="")["message"], "已更新 mom-phone")
        self.assertEqual(self.users()["mom-phone"], {"token": "m", "config": "a.json"})
        self.assertNotIn("<h3>未分類 ", self.page())
        self.assertEqual(self.post("/admin/users/u/edit", token="t", owner="x" * 65)["type"], "error")

    def test_qr_code(self):
        response = self.client.get("/admin/users/u/qr", auth=("admin", "pw"))
        self.assertEqual((response.mimetype, response.headers["Cache-Control"]), ("image/svg+xml", "no-store"))
        self.assertEqual(self.client.get("/admin/users/u/qr").status_code, 401)
        self.assertEqual(self.client.get("/admin/users/nobody/qr", auth=("admin", "pw")).status_code, 404)
        link = html.unescape(re.search(r'data-import="([^"]+)"', self.page())[1])
        self.assertEqual(link, "sing-box://import-remote-profile?url=http%3A%2F%2Flocalhost%2Fsub%3Fu%3Du%26t%3Dt#u")

    def test_tokens_cache(self):
        tokens.load_tokens()["users"].clear()
        self.assertIn("u", self.users())
        text = tokens.TOKENS_PATH.read_text().replace("token: t", "token: x")
        tokens.TOKENS_PATH.write_text(text)
        self.assertEqual(self.users()["u"]["token"], "x")

    def test_concurrent_edits_are_not_lost(self):
        def add(index):
            with tokens.edit_tokens() as data:
                data["users"][f"n{index}"] = {"token": "t", "config": "a.json"}

        threads = [threading.Thread(target=add, args=(index,)) for index in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.users()), 21)

    def test_symlink_outside_configs_is_hidden(self):
        outside = self.root / "secret.json"
        outside.write_text("{}")
        (self.root / "configs" / "link.json").symlink_to(outside)
        self.assertEqual(configs.list_configs(), ["a.json", "home/b.json"])


if __name__ == "__main__":
    unittest.main()
