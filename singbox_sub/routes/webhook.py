import hashlib
import hmac

import ujson as json
from flask import Blueprint, abort, request

from ..gitsync import repo_branch, sync_enabled, trigger_sync, webhook_secret

webhook_bp = Blueprint("webhook", __name__)

MAX_PAYLOAD_BYTES = 5 * 1024 * 1024


@webhook_bp.route("/webhook/gitea", methods=["POST"])
def gitea():
    secret = webhook_secret()
    if not sync_enabled() or not secret:
        abort(404)
    if request.content_length is None:
        abort(411)
    if request.content_length > MAX_PAYLOAD_BYTES:
        abort(413)

    body = request.get_data()
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    provided = request.headers.get("X-Gitea-Signature", "")
    if not hmac.compare_digest(expected.encode(), provided.encode()):
        abort(403)

    try:
        payload = json.loads(body)
    except ValueError:
        abort(400)
    if request.headers.get("X-Gitea-Event") != "push" or not isinstance(payload, dict):
        return "ignored"
    if payload.get("ref") != f"refs/heads/{repo_branch()}":
        return "ignored"

    trigger_sync()
    return "accepted", 202
