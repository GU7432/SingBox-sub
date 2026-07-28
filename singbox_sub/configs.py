import os

import ujson as json
from werkzeug.utils import secure_filename

from .settings import CONFIG_DIR
from .storage import atomic_write_text


def parse_json_text(raw):
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"JSON 格式錯誤：{exc}") from exc


def format_json(data):
    return json.dumps(data, ensure_ascii=False, indent=2)


def sanitize_config_name(name):
    raw_name = (name or "").strip()
    if not raw_name:
        raise ValueError("缺少 config 檔名")
    if raw_name != os.path.basename(raw_name) or "/" in raw_name or "\\" in raw_name:
        raise ValueError("config 檔名不可包含路徑")

    safe_name = secure_filename(raw_name)
    if not safe_name or safe_name != raw_name:
        raise ValueError("config 檔名只能包含安全字元")
    if not safe_name.lower().endswith(".json"):
        raise ValueError("config 檔名必須以 .json 結尾")
    return safe_name


def config_path(name):
    safe_name = sanitize_config_name(name)
    base = CONFIG_DIR.resolve()
    path = (base / safe_name).resolve()
    if os.path.commonpath([base, path]) != os.fspath(base):
        raise ValueError("config 路徑不合法")
    return path


def list_configs():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    names = []
    for path in CONFIG_DIR.iterdir():
        try:
            safe_name = sanitize_config_name(path.name)
        except ValueError:
            continue
        if safe_name == path.name and config_path(safe_name).is_file():
            names.append(path.name)
    return sorted(names)


def load_config_text(name):
    return config_path(name).read_text(encoding="utf-8")


def load_config_json(name):
    return json.loads(load_config_text(name))


def save_config_text(name, raw):
    """驗證 JSON 格式後寫入 config 檔案，不重新格式化。"""
    parse_json_text(raw)
    atomic_write_text(config_path(name), raw)


def create_config(name):
    """建立一個空的 config 檔案。"""
    safe_name = sanitize_config_name(name)
    path = config_path(safe_name)
    if path.exists():
        raise ValueError("config 檔案已存在")
    atomic_write_text(path, "{}\n")


def delete_config(name):
    """刪除 config 檔案。"""
    safe_name = sanitize_config_name(name)
    path = config_path(safe_name)
    if not path.exists():
        raise ValueError("找不到指定 config")
    path.unlink()