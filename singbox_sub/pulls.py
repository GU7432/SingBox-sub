"""訂閱的拉取限制（記憶體）與最後一次拉取紀錄（data/pulls.json）。"""
import json
import logging
import threading
import time

from .settings import PULLS_PATH
from .storage import atomic_write_text

logger = logging.getLogger(__name__)

DEFAULT_PULL_LIMIT = 10

_lock = threading.Lock()
_windows = {}


def retry_after(name, version, interval, limit):
    """同一份內容在 interval 秒內最多拉 limit 次；可拉取時回傳 0，否則回傳要等的秒數。

    內容更新後 version 會改變並重新計數，所以新設定一定拉得到。
    """
    if interval <= 0:
        return 0
    now = time.monotonic()
    with _lock:
        seen, started, count = _windows.get(name, (None, 0, 0))
        if seen != version or now - started >= interval:
            started, count = now, 0
        if count >= limit:
            return int(started + interval - now) + 1
        _windows[name] = (version, started, count + 1)
    return 0


def load_pulls():
    try:
        data = json.loads(PULLS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update(change):
    # 紀錄只供後台顯示，寫入失敗不可影響訂閱。
    try:
        with _lock:
            pulls = load_pulls()
            change(pulls)
            atomic_write_text(PULLS_PATH, json.dumps(pulls, ensure_ascii=False, indent=2))
    except OSError:
        logger.exception("無法寫入拉取紀錄")


def record_pull(name, ip, version):
    at = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    _update(lambda pulls: pulls.update({name: {"at": at, "ip": ip, "version": version}}))


def forget_pulls(name):
    with _lock:
        _windows.pop(name, None)
    _update(lambda pulls: pulls.pop(name, None))
