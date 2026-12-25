from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from .auth import trusted_proxy_count
from .gitsync import start_background_sync
from .routes.admin import admin_bp
from .routes.subscription import subscription_bp
from .routes.webhook import webhook_bp


def create_app():
    app = Flask(__name__)
    proxies = trusted_proxy_count()
    if proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=1, x_host=1)

    app.register_blueprint(admin_bp)
    app.register_blueprint(subscription_bp)
    app.register_blueprint(webhook_bp)

    start_background_sync()

    return app
