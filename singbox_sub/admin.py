from flask import redirect, render_template, url_for

from .configs import list_configs, load_config_text
from .gitsync import load_state, repo_branch, repo_files, sync_enabled, webhook_secret
from .tokens import load_tokens


def admin_redirect(message, message_type="ok", selected_config=None, anchor=None):
    args = {"message": message, "type": message_type}
    if selected_config:
        args["config"] = selected_config
    return redirect(url_for("admin.index", _anchor=anchor, **args))


def build_config_tree(configs):
    """把 config 路徑整理成巢狀資料夾，供檔案瀏覽器使用。"""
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

    if selected_config not in configs:
        if selected_config and not message:
            message, message_type = f"找不到 config：{selected_config}", "error"
        selected_config = configs[0] if configs else None
        selected_json = None

    # 驗證失敗時會帶回使用者輸入的內容，尚未存檔。
    unsaved = selected_json is not None
    if selected_config and selected_json is None:
        selected_json = load_config_text(selected_config)

    managed = repo_files()
    repo_configs = [config for config in configs if config in managed]
    local_configs = [config for config in configs if config not in managed]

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
        repo_configs=repo_configs,
        repo_tree=build_config_tree(repo_configs),
        repo_groups=group_configs(repo_configs),
        local_configs=local_configs,
        local_tree=build_config_tree(local_configs),
        local_groups=group_configs(local_configs),
        config_users=config_users,
        users=users,
        subscription_urls=subscription_urls,
        selected_config=selected_config,
        selected_json=selected_json or "",
        unsaved=unsaved,
        message=message,
        message_type=message_type,
        sync_enabled=sync_enabled(),
        sync_state=load_state() if sync_enabled() else {},
        sync_branch=repo_branch(),
        webhook_enabled=bool(webhook_secret()),
    )