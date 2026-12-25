import io
import math

import segno
from flask import Blueprint, Response, abort, redirect, request, url_for

from ..admin import admin_redirect, import_url, render_admin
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
from ..gitsync import SyncError, repo_files, run_sync, sync_enabled
from ..pulls import forget_pulls
from ..tokens import edit_tokens, load_tokens

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")
admin_bp.before_request(reject_cross_site_post)

CONFIGS_ANCHOR = "configs-title"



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
    uploaded = request.files.get("file")
    if not uploaded or not uploaded.filename:
        return configs_redirect("請選擇要上傳的 JSON 檔案。", "error")

    try:
        name = local_config_name(uploaded.filename)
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
    try:
        name = local_config_name(request.form.get("name"))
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
        name = local_config_name(name)

        users = load_tokens().get("users", {}) or {}
        used_by = [
            username
            for username, info in users.items()
            if info.get("config") == name
        ]
        if used_by:
            names = ", ".join(sorted(used_by))
            return configs_redirect(f"無法刪除 {name}：{names} 正在使用，請先讓這些訂閱改用其他 config", "error", name)

        configs_delete(name)
    except ValueError as exc:
        return configs_redirect(str(exc), "error")

    return configs_redirect(f"已刪除 config：{name}")


@admin_bp.route("/configs/<path:name>", methods=["POST"])
@admin_auth_required
def save_config(name):
    raw = request.form.get("json_text", "")
    try:
        name = local_config_name(name)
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


def local_config_name(name):
    name = sanitize_config_name(name)
    if name in repo_files():
        raise ValueError(f"{name} 由 git repo 管理，請到 repo 修改後 push")
    return name


def existing_config(name):
    name = sanitize_config_name(name)
    if not config_path(name).exists():
        raise ValueError("指定的 config 不存在")
    return name


def submitted_token():
    """自訂的 token；留空時隨機產生。"""
    token = (request.form.get("token") or "").strip()
    if not token:
        return generate_token()
    if len(token) > 256 or not token.isprintable() or " " in token:
        raise ValueError("token 不可包含空白或控制字元，長度最多 256")
    return token


def submitted_owner():
    owner = (request.form.get("owner") or "").strip()
    if len(owner) > 64 or not owner.isprintable():
        raise ValueError("使用者名稱不可包含控制字元，長度最多 64")
    return owner


def set_owner(user, owner):
    if owner:
        user["owner"] = owner
    else:
        user.pop("owner", None)


def require_user(tokens, name):
    if name not in tokens["users"]:
        raise ValueError("找不到指定的訂閱")
    return tokens["users"][name]


@admin_bp.route("/users", methods=["POST"])
@admin_auth_required
def users():
    username = (request.form.get("username") or "").strip()
    try:
        token = submitted_token()
        owner = submitted_owner()
        config = existing_config(request.form.get("config"))
        if not username_is_valid(username):
            raise ValueError("訂閱名稱只能包含英數字、底線、連字號與句點，長度最多 64")
        with edit_tokens() as tokens:
            if username in tokens["users"]:
                raise ValueError(f"訂閱 {username} 已存在，請換一個名稱，例如 {username}-2")
            tokens["users"][username] = {"token": token, "config": config}
            set_owner(tokens["users"][username], owner)
    except ValueError as exc:
        return back_redirect(str(exc), "error")
    return back_redirect(f"已新增訂閱：{username}")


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


@admin_bp.route("/users/<name>/edit", methods=["POST"])
@admin_auth_required
def edit_user(name):
    try:
        token = submitted_token()
        owner = submitted_owner()
        with edit_tokens() as tokens:
            user = require_user(tokens, name)
            token_changed = user.get("token") != token
            user["token"] = token
            set_owner(user, owner)
    except ValueError as exc:
        return back_redirect(str(exc), "error")
    if token_changed:
        return back_redirect(f"已更新 {name} 的 token，舊的訂閱網址已失效")
    return back_redirect(f"已更新 {name}")


@admin_bp.route("/users/<name>/qr")
@admin_auth_required
def user_qr(name):
    user = load_tokens()["users"].get(name)
    if user is None:
        abort(404)
    image = io.BytesIO()
    segno.make(import_url(name, user.get("token", "")), error="l", micro=False).save(
        image, kind="svg", light="white", omitsize=True
    )
    # 圖片內含 token，不可留在快取。
    return Response(image.getvalue(), mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})


@admin_bp.route("/users/<name>/delete", methods=["POST"])
@admin_auth_required
def delete_user(name):
    try:
        with edit_tokens() as tokens:
            require_user(tokens, name)
            del tokens["users"][name]
    except ValueError as exc:
        return back_redirect(str(exc), "error")
    forget_pulls(name)
    return back_redirect(f"已刪除訂閱：{name}")


@admin_bp.route("/pull-limit", methods=["POST"])
@admin_auth_required
def edit_pull_limit():
    try:
        minutes = float(request.form.get("minutes", ""))
        limit = int(request.form.get("limit", ""))
    except ValueError:
        return back_redirect("拉取限制必須是數字", "error")
    if not math.isfinite(minutes) or not 0 <= minutes <= 10080 or not 1 <= limit <= 10000:
        return back_redirect("拉取限制超出範圍：時間 0～10080 分鐘，次數 1～10000", "error")
    with edit_tokens() as tokens:
        tokens["min_pull_interval"] = round(minutes * 60)
        tokens["pull_limit"] = limit
    return back_redirect("已更新拉取限制" if minutes else "已關閉拉取限制")
