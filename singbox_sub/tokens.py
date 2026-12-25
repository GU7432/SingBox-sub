import copy
import threading
from contextlib import contextmanager

import yaml

from .settings import TOKENS_PATH
from .storage import atomic_write_text

# libyaml 版本快很多；沒有時退回純 Python 版本。
_Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_lock = threading.RLock()
_cache = (None, None)


def _signature(path):
    stat = path.stat()
    return path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def load_tokens():
    """讀取 tokens.yaml；檔案沒變就用快取，手動修改檔案仍會立即生效。"""
    global _cache
    with _lock:
        try:
            signature = _signature(TOKENS_PATH)
        except FileNotFoundError:
            return {"users": {}, "ip_whitelist": [], "min_pull_interval": 1800}

        if _cache[0] != signature:
            with TOKENS_PATH.open("r", encoding="utf-8") as file:
                data = yaml.load(file, Loader=_Loader) or {}
            data.setdefault("users", {})
            data.setdefault("ip_whitelist", [])
            data.setdefault("min_pull_interval", 1800)
            _cache = (signature, data)
        # 回傳副本，避免呼叫端改到快取。
        return copy.deepcopy(_cache[1])


def save_tokens(data):
    atomic_write_text(
        TOKENS_PATH,
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
    )


@contextmanager
def edit_tokens():
    """讀取、修改並儲存；鎖住整個過程，避免同時操作時互相覆蓋。"""
    with _lock:
        data = load_tokens()
        yield data
        save_tokens(data)
