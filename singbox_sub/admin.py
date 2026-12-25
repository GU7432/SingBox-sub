from flask import redirect, render_template, url_for

from .configs import config_path, list_configs, load_config_text
from .gitsync import load_state, repo_branch, sync_enabled, webhook_secret
from .tokens import load_tokens


def admin_redirect(message, message_type="ok", selected_config=None):
    args = {"message": message, "type": message_type}
    if selected_config:
        args["config"] = selected_config
    return redirect(url_for("admin.index", **args))


def build_config_tree(configs):
    """把 config 路徑整理成巢狀資料夾，供左側的檔案瀏覽器使用。"""
    root = {"path": "", "folders": {}, "files": [], "count": 0}
    for config in configs:
        node = root
        node["count"] += 1
        for folder in config.split("/")[:-1]:
            path = f"{node['path']}{folder}/"
            node = node["folders"].setdefault(
                folder, {"path": path, "folders": {}, "files": [], "count": 0}
            )
            node["count"] += 1
        node["files"].append(config)
    return root


def group_configs(configs):
    """依資料夾分組，供下拉選單的 optgroup 使用；根目錄的 key 是空字串。"""
    groups = {"": []}
    for config in configs:
        groups.setdefault(config.rpartition("/")[0], []).append(config)
    return groups


def render_admin(message=None, message_type="ok", selected_config=None, selected_json=None):
    tokens = load_tokens()
    users = tokens.get("users", {}) or {}
    configs = list_configs()
    config_users = {config: [] for config in configs}

    for username, info in users.items():
        user_config = info.get("config")
        if user_config in config_users:
            config_users[user_config].append(username)

    selected_config = selected_config or (configs[0] if configs else None)

    if selected_config and selected_json is None:
        path = config_path(selected_config)
        if path.exists():
            selected_json = load_config_text(selected_config)
        else:
            selected_config = None
            selected_json = ""

    subscription_urls = {
        username: url_for(
            "subscription.sub",
            u=username,
            t=info.get("token", ""),
            _external=True,
        )
        for username, info in users.items()
    }

    return render_template(
        "admin.html",
        configs=configs,
        config_tree=build_config_tree(configs),
        config_groups=group_configs(configs),
        config_users=config_users,
        users=users,
        subscription_urls=subscription_urls,
        selected_config=selected_config,
        selected_json=selected_json or "",
        message=message,
        message_type=message_type,
        sync_enabled=sync_enabled(),
        sync_state=load_state() if sync_enabled() else {},
        sync_branch=repo_branch(),
        webhook_enabled=bool(webhook_secret()),
    )