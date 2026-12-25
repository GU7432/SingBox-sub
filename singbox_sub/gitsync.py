"""從 git repo（例如自架 Gitea）單向同步 config 到 data/configs/。

repo 檔案在後台唯讀，與本地檔案共用 data/configs/。先檢查 repo 內所有 JSON，
全部通過才寫入；任何錯誤都保留現有檔案。
"""

import base64
import json
import logging
import os
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .configs import config_path, parse_json_text, prune_empty_dirs, sanitize_config_name
from .settings import CONFIG_BACKUP_DIR, SYNC_STATE_PATH
from .storage import atomic_write_text
from .tokens import load_tokens

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL = 600
# 低於 gunicorn 預設的 30 秒 worker timeout，讓後台的手動同步能回報錯誤。
SYNC_TIMEOUT = 25

# 與訂閱限流相同，假設只有單一 process（gunicorn 預設 1 個 worker）。
_sync_lock = threading.Lock()


class SyncError(Exception):
    pass


class SyncBusy(SyncError):
    pass


@dataclass(frozen=True)
class RepoSettings:
    url: str
    branch: str = "main"
    subdir: str = ""
    username: str = "git"
    token: str = field(default="", repr=False)

    @property
    def source(self):
        return [self.url, self.branch, self.subdir]


def _env(name, default=""):
    return os.environ.get(name, "").strip() or default


def sync_enabled():
    return bool(_env("CONFIG_REPO_URL"))


def webhook_secret():
    return _env("CONFIG_REPO_WEBHOOK_SECRET")


def repo_branch():
    return _env("CONFIG_REPO_BRANCH", "main")


def sync_interval():
    raw = _env("CONFIG_REPO_SYNC_INTERVAL", str(DEFAULT_INTERVAL))
    try:
        value = int(raw)
    except ValueError:
        logger.warning("CONFIG_REPO_SYNC_INTERVAL 不是整數，改用 %s 秒", DEFAULT_INTERVAL)
        return DEFAULT_INTERVAL
    return max(value, 60) if value > 0 else 0


def load_repo_settings():
    settings = RepoSettings(
        url=_env("CONFIG_REPO_URL"),
        branch=repo_branch(),
        subdir=_env("CONFIG_REPO_SUBDIR").strip("/"),
        username=_env("CONFIG_REPO_USERNAME", "git"),
        token=_env("CONFIG_REPO_TOKEN"),
    )
    parts = urlsplit(settings.url)
    if parts.username is not None or parts.password is not None:
        raise SyncError("CONFIG_REPO_URL 不可包含帳號密碼，請改用 CONFIG_REPO_TOKEN")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SyncError("CONFIG_REPO_URL 必須是 https:// 網址")
    if settings.token and parts.scheme != "https":
        raise SyncError("使用 CONFIG_REPO_TOKEN 時，CONFIG_REPO_URL 必須是 https://，避免 token 明文傳輸")
    return settings


def load_state():
    try:
        state = json.loads(SYNC_STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    return state if isinstance(state, dict) else {}


def repo_files():
    """目前由 repo 管理的檔名；未啟用同步時，全部都是本地檔案。"""
    return set(load_state().get("files", [])) if sync_enabled() else set()


def _save_state(state):
    atomic_write_text(SYNC_STATE_PATH, json.dumps(state, ensure_ascii=False, indent=2))


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _git_env(settings):
    options = [("safe.directory", "*"), ("http.followRedirects", "false")]
    if settings.token:
        credential = f"{settings.username}:{settings.token}".encode()
        header = "Authorization: Basic " + base64.b64encode(credential).decode()
        options.append(("http.extraHeader", header))

    # 用環境變數傳設定，token 不會出現在命令列參數或磁碟上。
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    env["GIT_CONFIG_COUNT"] = str(len(options))
    for index, (key, value) in enumerate(options):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


class _Git:
    def __init__(self, directory, settings):
        self.directory = directory
        self.env = _git_env(settings)
        self.deadline = time.monotonic() + SYNC_TIMEOUT

    def __call__(self, *args, stdin=b""):
        try:
            process = subprocess.Popen(
                ["git", *args],
                cwd=self.directory,
                env=self.env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise SyncError("找不到 git 指令，請先安裝 git") from exc

        try:
            remaining = max(self.deadline - time.monotonic(), 0.1)
            stdout, stderr = process.communicate(stdin, timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            # git 會另開 git-remote-https，必須整個 process group 一起結束。
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise SyncError(f"同步逾時（{SYNC_TIMEOUT} 秒）") from exc

        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace").strip()[-500:]
            raise SyncError(f"git {args[0]} 失敗：{detail}")
        return stdout


def _remote_commit(git, settings):
    ref = f"refs/heads/{settings.branch}"
    output = git("ls-remote", "--", settings.url, ref).decode()
    for line in output.splitlines():
        commit, _, name = line.partition("\t")
        if name == ref:
            return commit
    raise SyncError(f"repo 沒有 branch：{settings.branch}")


def _read_blobs(git, object_ids):
    output = git("cat-file", "--batch", stdin="".join(f"{oid}\n" for oid in object_ids).encode())
    blobs = []
    position = 0
    for _ in object_ids:
        header_end = output.index(b"\n", position)
        size = int(output[position:header_end].split()[2])
        start = header_end + 1
        blobs.append(output[start:start + size])
        position = start + size + 1
    return blobs


def _fetch_configs(git, settings):
    """回傳 (commit, {檔名: 內容}, 警告)。"""
    git("init", "--quiet", "--bare")
    git(
        "fetch", "--quiet", "--depth=1", "--no-tags",
        "--", settings.url, f"refs/heads/{settings.branch}",
    )
    commit = git("rev-parse", "FETCH_HEAD").decode().strip()
    listing = git("ls-tree", "-r", "-z", f"{commit}:{settings.subdir}")

    entries = []
    warnings = []
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, _, raw_path = entry.partition(b"\t")
        mode, _, object_id = meta.decode().split()
        path = raw_path.decode("utf-8", "replace")
        if not path.lower().endswith(".json"):
            continue
        if any(part.startswith(".") for part in path.split("/")):
            continue  # .gitea/、.vscode/ 等工具目錄
        if mode not in ("100644", "100755"):
            warnings.append(f"略過 {path}：不支援 symlink")
            continue
        try:
            entries.append((sanitize_config_name(path), object_id))
        except ValueError as exc:
            warnings.append(f"略過 {path}：{exc}")

    if not entries:
        raise SyncError("repo 內找不到任何 .json 檔案，請檢查 branch 與 CONFIG_REPO_SUBDIR")

    files = {}
    errors = []
    blobs = _read_blobs(git, [object_id for _, object_id in entries])
    for (name, _), blob in zip(entries, blobs):
        try:
            text = blob.decode("utf-8")
            parse_json_text(text)
        except UnicodeDecodeError:
            errors.append(f"{name}：不是 UTF-8 編碼")
        except ValueError as exc:
            errors.append(f"{name}：{exc}")
        else:
            files[name] = text
    if errors:
        raise SyncError(f"commit {commit[:8]} 未套用。" + "；".join(errors))
    return commit, files, warnings


def _backup(name, content):
    path = CONFIG_BACKUP_DIR / name
    if path.exists():
        path = path.with_name(f"{path.name}.{int(time.time())}")
    atomic_write_text(path, content.decode("utf-8", "replace"))


def _publish(files, previous):
    """寫入 repo 檔案並清掉 repo 已刪除的檔案，回傳 (轉為本地的檔名, 警告)。"""
    users = load_tokens().get("users", {}) or {}
    bound = {info.get("config") for info in users.values()}
    managed = set(previous.get("files", []))
    warnings = []

    for name, text in files.items():
        path = config_path(name)
        content = text.encode("utf-8")
        if path.exists():
            current = path.read_bytes()
            if current == content:
                continue
            if name not in managed:
                _backup(name, current)
                warnings.append(f"本地的 {name} 與 repo 同名，已改用 repo 版本；原內容備份在 data/configs-backup/")
        atomic_write_text(path, text)

    # 仍被使用者綁定的檔案不刪，轉為本地檔案，由管理者自行處理。
    retained = {name for name in previous.get("retained", []) if name not in files and config_path(name).exists()}
    for name in managed - set(files):
        path = config_path(name)
        if not path.exists():
            continue
        if name in bound:
            retained.add(name)
        else:
            path.unlink()
            prune_empty_dirs(path)
    return sorted(retained), warnings


def _sync(settings, force):
    previous = load_state()
    with tempfile.TemporaryDirectory(prefix="singbox-sub-") as directory:
        git = _Git(directory, settings)
        if (
            not force
            and not previous.get("error")
            and previous.get("source") == settings.source
            and previous.get("commit") == _remote_commit(git, settings)
        ):
            return previous
        commit, files, warnings = _fetch_configs(git, settings)

    retained, replaced = _publish(files, previous)
    state = {
        "source": settings.source,
        "commit": commit,
        "synced_at": _now(),
        "files": sorted(files),
        "retained": retained,
        "warnings": warnings + replaced,
        "error": None,
    }
    _save_state(state)
    logger.info("已同步 config repo：%s（%s 個檔案）", commit[:8], len(files))
    return state


def run_sync(force=False, wait=True):
    """執行一次同步；失敗時記錄錯誤並丟出 SyncError。"""
    if not _sync_lock.acquire(blocking=wait):
        raise SyncBusy("另一個同步正在進行中，請稍後再試")
    try:
        try:
            return _sync(load_repo_settings(), force)
        except Exception as exc:
            if not isinstance(exc, SyncError):
                logger.exception("同步 config repo 時發生未預期錯誤")
            message = str(exc) or type(exc).__name__
            try:
                _save_state({**load_state(), "error": message, "error_at": _now()})
            except OSError:
                logger.exception("無法寫入同步狀態")
            raise SyncError(message) from exc
    finally:
        _sync_lock.release()


def _run_in_background(force):
    try:
        run_sync(force=force)
    except SyncError as exc:
        logger.error("同步 config repo 失敗：%s", exc)


def trigger_sync():
    """在背景同步，讓 webhook 能立即回應。"""
    threading.Thread(target=_run_in_background, args=(False,), daemon=True).start()


def _poll(interval):
    _run_in_background(True)
    while interval:
        time.sleep(interval)
        _run_in_background(False)


def start_background_sync():
    if sync_enabled():
        threading.Thread(target=_poll, args=(sync_interval(),), daemon=True).start()
