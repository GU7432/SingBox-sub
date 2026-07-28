import yaml

from .settings import TOKENS_PATH
from .storage import atomic_write_text


def load_tokens():
    if not TOKENS_PATH.exists():
        return {"users": {}, "ip_whitelist": [], "min_pull_interval": 1800}

    with TOKENS_PATH.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}

    data.setdefault("users", {})
    data.setdefault("ip_whitelist", [])
    data.setdefault("min_pull_interval", 1800)
    return data


def save_tokens(data):
    atomic_write_text(
        TOKENS_PATH,
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
    )