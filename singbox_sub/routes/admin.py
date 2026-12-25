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
from ..tokens import edit_tokens, load_tokens

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")
admin_bp.before_request(reject_cross_site_post)

CONFIGS_ANCHOR = "configs-title"
READ_ONLY_MESSAGE = "config 由 git repo 管理，請到 repo 修改後 push。"



def configs_redirect(message, message_type="ok", selected_config=None):
    return admin_redirect(message, message_type, selected_config, CONFIGS_ANCHOR)


def back_redirect(message, message_type="ok"):
    # 操作後留在原本檢視的 config。
    return admin_redirect(message, message_type, request.form.get("view"))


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
        return configs_redirect(READ_ONLY_MESSAGE, "error")

    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        return configs_redirect("請選擇要上傳的 JSON 檔案。", "error")

    try:
        name = sanitize_config_name(uploaded.filename)
        if config_path(name).exists() and request.form.get("overwrite") != "1":
            raise ValueError(f"{name} 已存在，未覆蓋")
        raw = uploaded.read().decode("utf-8")
        save_config_text(name, raw)
    except (UnicodeDecodeError, ValueError) as exc:
        return configs_redirect(str(exc), "error")

    return configs_redirect(f"已上傳 config：{name}", selected_config=name)


@admin_bp.route("/configs/new", methods=["POST"])
@admin_auth_required
def new_config():
    if sync_enabled():
        return configs_redirect(READ_ONLY_MESSAGE, "error")

    try:
        name = request.form.get("name", "")
        create_config(name)
    except ValueError as exc:
        return configs_redirect(str(exc), "error")

    return configs_redirect(f"已建立空白 config：{name}", selected_config=name)


@admin_bp.route("/configs/<path:name>")
@admin_auth_required
def load_config(name):
    try:
        name = sanitize_config_name(name)
        if not config_path(name).exists():
            abort(404)
    except ValueError:
        abort(404)
    return redirect(url_for("admin.index", config=name, _anchor=CONFIGS_ANCHOR))


@admin_bp.route("/configs/<path:name>/delete", methods=["POST"])
@admin_auth_required
def delete_config(name):
    try:
        name = sanitize_config_name(name)
        if sync_enabled() and name in load_state().get("files", []):
            return configs_redirect(READ_ONLY_MESSAGE, "error", name)

        users = load_tokens().get("users", {}) or {}
        used_by = [
            username
            for username, info in users.items()
            if info.get("config") == name
        ]
        if used_by:
            names = ", ".join(sorted(used_by))
            return configs_redirect(f"無法刪除，這個 config 正在被使用者使用：{names}", "error", name)

        configs_delete(name)
    except ValueError as exc:
        return configs_redirect(str(exc), "error")

    return configs_redirect(f"已刪除 config：{name}")


@admin_bp.route("/configs/<path:name>", methods=["POST"])
@admin_auth_required
def save_config(name):
    if sync_enabled():
        return configs_redirect(READ_ONLY_MESSAGE, "error")

    raw = request.form.get("json_text", "")
    try:
        name = sanitize_config_name(name)
        save_config_text(name, raw)
    except ValueError as exc:
        return render_admin(str(exc), "error", selected_config=name, selected_json=raw), 400

    return configs_redirect(f"已儲存 config：{name}", selected_config=name)


@admin_bp.route("/sync", methods=["POST"])
@admin_auth_required
def sync_configs():
    if not sync_enabled():
        return back_redirect("尚未設定 CONFIG_REPO_URL。", "error")
    try:
        state = run_sync(force=True, wait=False)
    except SyncError as exc:
        return back_redirect(f"同步失敗：{exc}", "error")
    return back_redirect(f"已同步至 commit {state['commit'][:8]}，共 {len(state['files'])} 個 config")


def existing_config(name):
    name = sanitize_config_name(name)
    if not config_path(name).exists():
        raise ValueError("指定的 config 不存在")
    return name


def require_user(tokens, name):
    if name not in tokens["users"]:
        raise ValueError("找不到指定使用者")
    return tokens["users"][name]


@admin_bp.route("/users", methods=["POST"])
@admin_auth_required
def users():
    username = (request.form.get("username") or "").strip()
    token = (request.form.get("token") or "").strip() or generate_token()
    try:
        config = existing_config(request.form.get("config"))
        if not username_is_valid(username):
            raise ValueError("使用者名稱只能包含英數字、底線、連字號與句點，長度最多 64")
        with edit_tokens() as tokens:
            if username in tokens["users"]:
                raise ValueError(f"使用者 {username} 已存在；要換 token 請用「重設訂閱網址」")
            tokens["users"][username] = {"token": token, "config": config}
    except ValueError as exc:
        return back_redirect(str(exc), "error")
    return back_redirect(f"已新增使用者：{username}")


@admin_bp.route("/users/<name>/config", methods=["POST"])
@admin_auth_required
def edit_user_config(name):
    try:
        config = existing_config(request.form.get("config"))
        with edit_tokens() as tokens:
            require_user(tokens, name)["config"] = config
    except ValueError as exc:
        return back_redirect(str(exc), "error")
    return back_redirect(f"已變更 {name} 的 config 為 {config}")


@admin_bp.route("/users/<name>/token", methods=["POST"])
@admin_auth_required
def reset_user_token(name):
    try:
        with edit_tokens() as tokens:
            require_user(tokens, name)["token"] = generate_token()
    except ValueError as exc:
        return back_redirect(str(exc), "error")
    return back_redirect(f"已重設 {name} 的訂閱網址，舊網址已失效")


@admin_bp.route("/users/<name>/delete", methods=["POST"])
@admin_auth_required
def delete_user(name):
    try:
        with edit_tokens() as tokens:
            require_user(tokens, name)
            del tokens["users"][name]
    except ValueError as exc:
        return back_redirect(str(exc), "error")
    return back_redirect(f"已刪除使用者：{name}")
