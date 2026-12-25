import html
import io
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from singbox_sub import configs, create_app, tokens


class AdminTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for patcher in (
            mock.patch.object(configs, "CONFIG_DIR", self.root / "configs"),
            mock.patch.object(tokens, "TOKENS_PATH", self.root / "tokens.yaml"),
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
        self.assertEqual(self.post("/admin/users/u/token")["type"], "ok")
        self.assertNotEqual(self.users()["u"]["token"], "t")
        self.assertEqual(self.client.get("/sub?u=u&t=t").status_code, 403)
        self.assertEqual(self.post("/admin/users/nobody/token")["type"], "error")

    def test_custom_token(self):
        self.assertEqual(self.post("/admin/users/u/token", token="我的+token&1")["type"], "ok")
        page = self.client.get("/admin", auth=("admin", "pw")).get_data(as_text=True)
        url = html.unescape(re.search(r'data-copy-text="([^"]+)"', page)[1])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get("/sub?u=u&t=t").status_code, 403)
        for bad in ("a b", "a\tb", "x" * 257, "我的+token&1"):
            self.assertEqual(self.post("/admin/users/u/token", token=bad)["type"], "error")
        self.assertEqual(self.users()["u"]["token"], "我的+token&1")

    def test_numeric_token(self):
        self.post("/admin/users/u/token", token="00123")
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
