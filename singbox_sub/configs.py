import hashlib
import json
import os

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
    """驗證 config 名稱；可用 / 表示子資料夾，例如 home/phone.json。"""
    safe_name = (name or "").strip()
    if not safe_name:
        raise ValueError("缺少 config 檔名")
    if "\\" in safe_name or not safe_name.isprintable():
        raise ValueError("config 檔名包含不允許的字元")
    for part in safe_name.split("/"):
        # 開頭是 . 的名稱一律拒絕，同時擋掉 .. 路徑穿越與隱藏檔。
        if not part or part.startswith(".") or part != part.strip():
            raise ValueError("config 路徑不合法")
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
    for directory, folders, files in os.walk(CONFIG_DIR):
        folders[:] = [folder for folder in folders if not folder.startswith(".")]
        prefix = os.path.relpath(directory, CONFIG_DIR).replace(os.sep, "/")
        prefix = "" if prefix == "." else f"{prefix}/"
        for file in files:
            name = prefix + file
            try:
                if sanitize_config_name(name) != name:
                    continue
                # 只有 symlink 可能指到 CONFIG_DIR 之外，需要解析實際路徑。
                if os.path.islink(os.path.join(directory, file)) and not config_path(name).is_file():
                    continue
            except ValueError:
                continue
            names.append(name)
    return sorted(names)


def load_config_text(name):
    return config_path(name).read_text(encoding="utf-8")


def content_version(raw):
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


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
    prune_empty_dirs(path)


def prune_empty_dirs(path):
    """刪除檔案後，移除 CONFIG_DIR 底下變空的上層資料夾。"""
    base = CONFIG_DIR.resolve()
    for parent in path.parents:
        if parent == base or base not in parent.parents:
            return
        try:
            parent.rmdir()
        except OSError:
            return
