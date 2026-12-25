from flask import Blueprint, abort, redirect, request, url_for

from ..admin import admin_redirect, render_admin
from ..auth import (
    admin_auth_required,
    generate_token,
    reject_cross_site_post,
    username_is_valid,
)
from ..configs import (
    config_path,
    create_config,
    sanitize_config_name,
    save_config_text,
)
from ..configs import (
    delete_config as configs_delete,
)
from ..gitsync import SyncError, load_state, run_sync, sync_enabled
from ..tokens import load_tokens, save_tokens

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")
admin_bp.before_request(reject_cross_site_post)

READ_ONLY_MESSAGE = "config 由 git repo 管理，請到 repo 修改後 push。"


@admin_bp.route("")
@admin_auth_required
def index():
    selected_config = request.args.get("config") or None
    message = request.args.get("message") or None
    message_type = request.args.get("type") or "ok"
    try:
        if selected_config:
            selected_config = sanitize_config_name(selected_config)
        return render_admin(message, message_type, selected_config)
    except ValueError as exc:
        return render_admin(str(exc), "error")


@admin_bp.route("/configs/upload", methods=["POST"])
@admin_auth_required
def upload_config():
    if sync_enabled():
        return admin_redirect(READ_ONLY_MESSAGE, "error")

    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        return admin_redirect("請選擇要上傳的 JSON 檔案。", "error")

    try:
        name = sanitize_config_name(uploaded.filename)
        raw = uploaded.read().decode("utf-8")
        save_config_text(name, raw)
    except (UnicodeDecodeError, ValueError) as exc:
        return admin_redirect(str(exc), "error")

    return admin_redirect(f"已上傳 config：{name}", selected_config=name)


@admin_bp.route("/configs/new", methods=["POST"])
@admin_auth_required
def new_config():
    if sync_enabled():
        return admin_redirect(READ_ONLY_MESSAGE, "error")

    try:
        name = request.form.get("name", "")
        create_config(name)
    except ValueError as exc:
        return admin_redirect(str(exc), "error")

    return admin_redirect(f"已建立空白 config：{name}", selected_config=name)


@admin_bp.route("/configs/<path:name>")
@admin_auth_required
def load_config(name):
    try:
        name = sanitize_config_name(name)
        if not config_path(name).exists():
            abort(404)
    except ValueError:
        abort(404)
    return redirect(url_for("admin.index", config=name))


@admin_bp.route("/configs/<path:name>/delete", methods=["POST"])
@admin_auth_required
def delete_config(name):
    try:
        name = sanitize_config_name(name)
        if sync_enabled() and name in load_state().get("files", []):
            return admin_redirect(READ_ONLY_MESSAGE, "error", name)

        users = load_tokens().get("users", {}) or {}
        used_by = [
            username
            for username, info in users.items()
            if info.get("config") == name
        ]
        if used_by:
            names = ", ".join(sorted(used_by))
            return admin_redirect(f"無法刪除，這個 config 正在被使用者使用：{names}", "error", name)

        configs_delete(name)
    except ValueError as exc:
        return admin_redirect(str(exc), "error")

    return admin_redirect(f"已刪除 config：{name}")


@admin_bp.route("/configs/<path:name>", methods=["POST"])
@admin_auth_required
def save_config(name):
    if sync_enabled():
        return admin_redirect(READ_ONLY_MESSAGE, "error")

    raw = request.form.get("json_text", "")
    try:
        name = sanitize_config_name(name)
        save_config_text(name, raw)
    except ValueError as exc:
        return render_admin(str(exc), "error", selected_config=name, selected_json=raw), 400

    return admin_redirect(f"已儲存 config：{name}", selected_config=name)


@admin_bp.route("/sync", methods=["POST"])
@admin_auth_required
def sync_configs():
    if not sync_enabled():
        return admin_redirect("尚未設定 CONFIG_REPO_URL。", "error")
    try:
        state = run_sync(force=True, wait=False)
    except SyncError as exc:
        return admin_redirect(f"同步失敗：{exc}", "error")
    return admin_redirect(f"已同步至 commit {state['commit'][:8]}，共 {len(state['files'])} 個 config")


@admin_bp.route("/users", methods=["POST"])
@admin_auth_required
def users():
    username = (request.form.get("username") or "").strip()
    selected_config = request.form.get("config") or ""
    token = (request.form.get("token") or "").strip()
    should_generate = request.form.get("generate_token") == "1"

    try:
        selected_config = sanitize_config_name(selected_config)
        if not config_path(selected_config).exists():
            raise ValueError("指定的 config 不存在")
        if not username_is_valid(username):
            raise ValueError("使用者名稱只能包含英數字、底線、連字號與句點，長度最多 64")
        if should_generate or not token:
            token = generate_token()

        tokens = load_tokens()
        tokens.setdefault("users", {})
        tokens["users"][username] = {"token": token, "config": selected_config}
        save_tokens(tokens)
    except ValueError as exc:
        return admin_redirect(str(exc), "error", selected_config=selected_config)

    return admin_redirect(f"已儲存使用者：{username}", selected_config=selected_config)


@admin_bp.route("/users/<name>/config", methods=["POST"])
@admin_auth_required
def edit_user_config(name):
    new_config = (request.form.get("config") or "").strip()
    try:
        new_config = sanitize_config_name(new_config)
        if not config_path(new_config).exists():
            raise ValueError("指定的 config 不存在")
        tokens = load_tokens()
        users = tokens.setdefault("users", {})
        if name not in users:
            raise ValueError("找不到指定使用者")
        users[name]["config"] = new_config
        save_tokens(tokens)
    except ValueError as exc:
        return admin_redirect(str(exc), "error")
    return admin_redirect(f"已變更 {name} 的 config 為 {new_config}")


@admin_bp.route("/users/<name>/delete", methods=["POST"])
@admin_auth_required
def delete_user(name):
    tokens = load_tokens()
    users = tokens.setdefault("users", {})
    if name in users:
        users.pop(name)
        save_tokens(tokens)
        return admin_redirect(f"已刪除使用者：{name}")
    return admin_redirect("找不到指定使用者。", "error")