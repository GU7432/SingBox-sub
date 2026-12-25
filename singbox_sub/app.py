from pathlib import Path

from flask import Flask, abort, request
from werkzeug.middleware.proxy_fix import ProxyFix

from .auth import trusted_proxy_count
from .gitsync import start_background_sync
from .routes.admin import admin_bp
from .routes.subscription import subscription_bp
from .routes.webhook import webhook_bp


def reject_encoded_slash():
    """拒絕路徑含 %2F 的請求。

    WSGI 伺服器會把 %2F 還原成 /，前方的代理（如 Cloudflare Access）則不會，
    因此 /admin%2Fusers 之類的網址能繞過只保護 /admin 的規則。
    """
    # gunicorn 用 RAW_URI、uWSGI 用 REQUEST_URI；都讀不到就無法得知原始路徑，
    # 視為不受支援的伺服器而拒絕，絕不靜默放行。
    raw = request.environ.get("RAW_URI") or request.environ.get("REQUEST_URI")
    if raw is None:
        abort(404)
    if "%2f" in raw.partition("?")[0].lower():
        abort(404)


def create_app():
    app = Flask(__name__)
    # CSS 網址帶版本號，瀏覽器可長期快取，更新後仍會立即換新。
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 31536000
    css = Path(app.static_folder) / "admin.css"
    app.jinja_env.globals["css_version"] = int(css.stat().st_mtime)
    proxies = trusted_proxy_count()
    if proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=1, x_host=1)

    app.before_request(reject_encoded_slash)
    app.register_blueprint(admin_bp)
    app.register_blueprint(subscription_bp)
    app.register_blueprint(webhook_bp)

    start_background_sync()

    return app
