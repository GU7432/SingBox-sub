import hashlib
import hmac
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from singbox_sub import configs, create_app, gitsync, pulls, tokens
from singbox_sub.routes import webhook


class GitSyncTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.repo = root / "repo"
        self.configs = root / "data" / "configs"
        self.backup = root / "data" / "configs-backup"
        self.settings = gitsync.RepoSettings(url=self.repo.as_uri())

        for patcher in (
            mock.patch.object(configs, "CONFIG_DIR", self.configs),
            mock.patch.object(tokens, "TOKENS_PATH", root / "data" / "tokens.yaml"),
            mock.patch.object(pulls, "PULLS_PATH", root / "data" / "pulls.json"),
            mock.patch.object(gitsync, "SYNC_STATE_PATH", root / "data" / "state.json"),
            mock.patch.object(gitsync, "CONFIG_BACKUP_DIR", self.backup),
            mock.patch.object(gitsync, "load_repo_settings", lambda: self.settings),
            mock.patch("singbox_sub.app.start_background_sync"),
            mock.patch.dict(os.environ, {
                "ADMIN_PASSWORD": "pw",
                "CONFIG_REPO_URL": "https://git.example.com/a/b.git",
                "CONFIG_REPO_WEBHOOK_SECRET": "s3cret",
            }),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit({"home/phone.json": '{"a": 1}', "公司/筆電 1.json": "{}", "readme.md": "x"})
        self.client = create_app().test_client()

    def git(self, *args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", *identity, *args], cwd=self.repo, check=True)

    def commit(self, files):
        for name, text in files.items():
            path = self.repo / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def bind(self, name):
        tokens.save_tokens({"users": {"u": {"token": "t", "config": name}}, "min_pull_interval": 0})

    def post(self, path, **kwargs):
        return self.client.post(path, auth=("admin", "pw"), **kwargs)

    def test_nested_sync_and_subscription(self):
        gitsync.run_sync()
        self.assertEqual(configs.list_configs(), ["home/phone.json", "公司/筆電 1.json"])
        self.bind("公司/筆電 1.json")
        self.assertEqual(self.client.get("/sub?u=u&t=t").get_data(as_text=True), "{}")
        self.assertNotIn("設定檔已從 repo 移除", self.client.get("/admin", auth=("admin", "pw")).get_data(as_text=True))
        page = self.client.get("/admin?config=home/phone.json", auth=("admin", "pw"))
        self.assertEqual(page.status_code, 200)
        self.assertIn("readonly", page.get_data(as_text=True))

    def test_invalid_json_changes_nothing_then_recovers(self):
        gitsync.run_sync()
        self.commit({"home/phone.json": '{"a": 2}', "bad.json": "{oops"})
        with self.assertRaisesRegex(gitsync.SyncError, "bad.json"):
            gitsync.run_sync()
        self.assertEqual(configs.load_config_text("home/phone.json"), '{"a": 1}')
        self.assertIn("bad.json", gitsync.load_state()["error"])
        self.commit({"bad.json": None})
        gitsync.run_sync()
        self.assertEqual(configs.load_config_text("home/phone.json"), '{"a": 2}')
        self.assertIsNone(gitsync.load_state()["error"])

    def test_removed_config_becomes_local_while_bound(self):
        gitsync.run_sync()
        self.bind("home/phone.json")
        self.commit({"home/phone.json": None, "公司/筆電 1.json": None, "new.json": "{}"})
        state = gitsync.run_sync()
        self.assertEqual(state["retained"], ["home/phone.json"])
        self.assertIn("設定檔已從 repo 移除", self.client.get("/admin", auth=("admin", "pw")).get_data(as_text=True))
        self.assertEqual(configs.list_configs(), ["home/phone.json", "new.json"])
        self.assertFalse((self.configs / "公司").exists())
        # 轉為本地檔案後不會自動刪除，改綁後可自行刪除。
        self.post("/admin/configs/home/phone.json/delete")
        self.assertIn("home/phone.json", configs.list_configs())
        self.bind("new.json")
        self.assertEqual(gitsync.run_sync(force=True)["retained"], ["home/phone.json"])
        self.post("/admin/configs/home/phone.json/delete")
        self.assertEqual(configs.list_configs(), ["new.json"])
        self.assertEqual(gitsync.run_sync(force=True)["retained"], [])

    def test_local_files_kept_and_backed_up(self):
        configs.save_config_text("local.json", "{}")
        configs.save_config_text("home/phone.json", '{"local": true}')
        gitsync.run_sync()
        self.assertIn("local.json", configs.list_configs())
        self.assertEqual((self.backup / "home/phone.json").read_text(), '{"local": true}')
        self.assertIn("home/phone.json", gitsync.load_state()["warnings"][0])

    def test_skips_hidden_and_symlink(self):
        (self.repo / "link.json").symlink_to("/etc/passwd")
        self.commit({".vscode/settings.json": "// comment"})
        state = gitsync.run_sync()
        self.assertEqual(state["files"], ["home/phone.json", "公司/筆電 1.json"])
        self.assertEqual(len(state["warnings"]), 1)

    def test_subdir(self):
        self.settings = gitsync.RepoSettings(url=self.repo.as_uri(), subdir="home")
        self.assertEqual(gitsync.run_sync()["files"], ["phone.json"])

    def test_repo_files_are_read_only(self):
        gitsync.run_sync()
        self.post("/admin/configs/home/phone.json", data={"json_text": "{}"})
        self.post("/admin/configs/home/phone.json/delete")
        upload = {"file": (io.BytesIO(b"{}"), "公司/筆電 1.json"), "overwrite": "1"}
        self.post("/admin/configs/upload", data=upload)
        self.assertEqual(configs.list_configs(), ["home/phone.json", "公司/筆電 1.json"])
        self.assertEqual(configs.load_config_text("home/phone.json"), '{"a": 1}')

    def test_local_files_are_editable_next_to_repo(self):
        gitsync.run_sync()
        self.post("/admin/configs/new", data={"name": "home/local.json"})
        self.post("/admin/configs/home/local.json", data={"json_text": '{"x": 1}'})
        gitsync.run_sync(force=True)
        self.assertEqual(configs.load_config_text("home/local.json"), '{"x": 1}')
        page = self.client.get("/admin?config=home/local.json", auth=("admin", "pw")).get_data(as_text=True)
        self.assertIn('data-path="local:home/" open>', page)
        self.assertIn('data-path="repo:home/" >', page)
        self.assertNotIn("readonly", page.split("<script>")[0])
        self.post("/admin/configs/home/local.json/delete")
        self.assertNotIn("home/local.json", configs.list_configs())

    def test_webhook(self):
        def send(body, secret="s3cret"):
            signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            headers = {"X-Gitea-Event": "push", "X-Gitea-Signature": signature}
            return self.client.post("/webhook/gitea", data=body, headers=headers).status_code

        with mock.patch.object(webhook, "trigger_sync") as trigger:
            self.assertEqual(send(b'{"ref": "refs/heads/main"}', "wrong"), 403)
            self.assertEqual(send(b'{"ref": "refs/heads/dev"}'), 200)
            trigger.assert_not_called()
            self.assertEqual(send(b'{"ref": "refs/heads/main"}'), 202)
            trigger.assert_called_once()

    def test_admin_folder_browser(self):
        gitsync.run_sync()
        page = self.client.get("/admin?config=home/phone.json", auth=("admin", "pw")).get_data(as_text=True)
        self.assertIn('<optgroup label="Git repo / 公司">', page)
        self.assertIn('data-path="repo:home/" open>', page)
        self.assertIn('data-path="repo:公司/" >', page)

    def test_config_names(self):
        for name in ("../a.json", "a/../b.json", "/a.json", "a//b.json", ".git/a.json", "a\\b.json", "a.txt"):
            with self.assertRaises(ValueError, msg=name):
                configs.sanitize_config_name(name)


class RepoSettingsTest(unittest.TestCase):
    def test_rejects_unsafe_urls(self):
        for url in ("http://git.example.com/a.git", "https://u:p@git.example.com/a.git", "file:///a"):
            with mock.patch.dict(os.environ, {"CONFIG_REPO_URL": url, "CONFIG_REPO_TOKEN": "t"}):
                with self.assertRaises(gitsync.SyncError, msg=url):
                    gitsync.load_repo_settings()


if __name__ == "__main__":
    unittest.main()
