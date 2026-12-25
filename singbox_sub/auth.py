import logging
import os
import secrets
from functools import wraps
from urllib.parse import urlsplit

from flask import Response, request

logger = logging.getLogger(__name__)


def admin_password():
    return os.environ.get("ADMIN_PASSWORD", "")


def admin_auth_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        password = admin_password()
        if not password:
            return Response(
                "ADMIN_PASSWORD is not set. Set it before using /admin.",
                status=503,
                mimetype="text/plain",
            )

        auth = request.authorization
        provided_password = auth.password if auth and auth.password is not None else ""
        password_matches = secrets.compare_digest(provided_password.encode(), password.encode())
        if not auth or auth.username != "admin" or not password_matches:
            return Response(
                "Authentication required",
                status=401,
                headers={"WWW-Authenticate": 'Basic realm="SingBox-sub Admin"'},
                mimetype="text/plain",
            )
        return view(*args, **kwargs)

    return wrapped


def reject_cross_site_post():
    """擋下其他網站借用瀏覽器已登入的 Basic Auth 送出的請求（CSRF）。"""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None

    fetch_site = request.headers.get("Sec-Fetch-Site")
    origin = request.headers.get("Origin")
    if fetch_site:
        allowed = fetch_site in ("same-origin", "none")
    elif origin:
        # 瀏覽器在 HTTP 頁面不會送 Sec-Fetch-Site。
        allowed = urlsplit(origin).netloc == request.host
    else:
        allowed = True  # curl 等非瀏覽器工具，沒有 CSRF 風險
    if allowed:
        return None
    return Response("已拒絕來自其他網站的請求", status=403, mimetype="text/plain")


def trusted_proxy_count():
    """前方可信任的反向代理層數，決定要採信幾層 X-Forwarded-For。"""
    raw = os.environ.get("TRUSTED_PROXY_COUNT", "").strip() or "1"
    try:
        return max(int(raw), 0)
    except ValueError:
        logger.warning("TRUSTED_PROXY_COUNT 不是整數，改用 1")
        return 1


def client_ip():
    # ProxyFix 已依信任層數處理 X-Forwarded-For；不可自行讀取，標頭可由客戶端偽造。
    return request.remote_addr


def generate_token():
    return secrets.token_urlsafe(64)


def username_is_valid(username):
    return bool(username) and len(username) <= 64 and all(
        ch.isalnum() or ch in "_.-" for ch in username
    )
