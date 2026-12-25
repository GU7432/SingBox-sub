"""每個訂閱最後一次的拉取紀錄（data/pulls.json）。"""
import json
import logging
import threading
import time

from .settings import PULLS_PATH
from .storage import atomic_write_text

logger = logging.getLogger(__name__)

_lock = threading.Lock()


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
    _update(lambda pulls: pulls.pop(name, None))
