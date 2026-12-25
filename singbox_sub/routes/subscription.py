import secrets

from flask import Blueprint, Response, abort, request

from ..auth import client_ip
from ..configs import content_version, load_config_text
from ..pulls import DEFAULT_PULL_LIMIT, record_pull, retry_after
from ..tokens import load_tokens

subscription_bp = Blueprint("subscription", __name__)


def token_matches(user, token):
    expected = (user or {}).get("token")
    return (
        isinstance(expected, str)
        and bool(expected)
        and secrets.compare_digest(expected.encode(), token.encode())
    )


@subscription_bp.route("/sub")
def sub():
    cfg = load_tokens()
    ip_allow = cfg.get("ip_whitelist", []) or []
    interval = int(cfg.get("min_pull_interval", 1800))
    limit = max(int(cfg.get("pull_limit", DEFAULT_PULL_LIMIT)), 1)

    username = request.args.get("u", "").strip()
    token = request.args.get("t", "").strip()
    ip = client_ip()

    if ip_allow and ip not in ip_allow:
        abort(403)
    user = cfg["users"].get(username)
    if not token_matches(user, token):
        abort(403)

    try:
        raw = load_config_text(user.get("config"))
    except (ValueError, FileNotFoundError):
        abort(404)

    version = content_version(raw)
    wait = retry_after(username, version, interval, limit)
    if wait:
        return Response("Too frequent", status=429, headers={"Retry-After": str(wait)})
    record_pull(username, ip, version)

    response = Response(raw, mimetype="application/json")
    response.set_etag(version)
    response.headers["Cache-Control"] = "no-store"
    return response.make_conditional(request)


@subscription_bp.route("/healthz")
def healthz():
    return "ok"
