# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Run the app locally (dev)
ADMIN_PASSWORD=your-strong-password uv run python main.py

# Run with uv directly
uv run python main.py

# Build Docker image
docker build -t singbox-sub .

# Run Docker container (with data volume)
docker run --rm -p 8000:8000 -e ADMIN_PASSWORD=your-strong-password -v ./data:/app/data singbox-sub

# Run tests
uv run python -m unittest discover -s tests

# CI: check.yml builds the image and runs the tests in it on every push to any branch and every PR (never publishes), and audits locked dependencies

# Lint / type-check — none configured (no linter, formatter, or type checker in pyproject.toml)
```

## Project Overview

SingBox-sub is a Flask app that serves [sing-box](https://github.com/SagerNet/sing-box) JSON proxy configs via token-protected subscription URLs. It includes a password-protected admin GUI at `/admin` for managing configs and users.

**Deployment:** Docker-based with GitHub Actions (builds on `v*` tag pushes, publishes to GHCR). The `data/` directory (tokens + configs) is mounted as a Docker volume.

## Architecture

```
main.py                          — Entry point (creates app via factory)
singbox_sub/
  __init__.py                    — Exports create_app
  app.py                         — Flask app factory, registers 3 blueprints, starts background git sync
  settings.py                    — Path constants (DATA_DIR, TOKENS_PATH, CONFIG_DIR)
  auth.py                        — Admin Basic-Auth, IP helpers, token generation, username validation
  storage.py                     — Low-level atomic file write utility
  tokens.py                      — User/token data: load_tokens, save_tokens (reads/writes data/tokens.yaml)
  pulls.py                       — Last-pull records (data/pulls.json)
  configs.py                     — Config file operations: path validation, CRUD, JSON parse/format
  gitsync.py                     — One-way config sync from a git repo (Gitea): fetch, validate, publish
  admin.py                       — Admin GUI rendering helpers: render_admin(), admin_redirect()
  routes/
    __init__.py                  — Empty
    admin.py                     — Admin route handlers (Blueprint: /admin), delegates to helpers
    subscription.py              — Subscription routes (Blueprint: /sub, /healthz)
    webhook.py                   — Gitea push webhook (Blueprint: /webhook/gitea)
  templates/admin.html           — Admin page (Jinja2, Chinese UI)
  static/admin.css               — Admin page styling
data/                            — Runtime data (not committed; Docker volume)
  tokens.yaml                    — Users, tokens, config bindings, IP whitelist
  pulls.json                     — Last pull per subscription: time, IP, content version
  configs/                       — sing-box JSON config files (may be nested)
  config-sync.json               — Last git sync state (commit, managed files, error)
  configs-backup/                — Local files replaced by the first git sync
```

### Key Design Decisions

- **App factory pattern** (`create_app()` in `app.py`) — allows gunicorn or dev server to create the app.
- **Blueprints** — `admin_bp` (prefix `/admin`), `webhook_bp` (`/webhook/gitea`) and `subscription_bp` (root `/sub` and `/healthz`).
- **ProxyFix middleware** — trusts `TRUSTED_PROXY_COUNT` hops of `X-Forwarded-For` (default 1, `0` disables it). Use `request.remote_addr` via `client_ip()`; never parse the header directly, clients can forge it.
- **Encoded slashes** — `reject_encoded_slash()` returns 404 for any request whose raw path contains `%2F`. gunicorn decodes it to `/` but proxies such as Cloudflare Access do not, so `/admin%2Fusers` would bypass a rule on `/admin`. `tests/test_paths.py` checks this through a real gunicorn.
- **CSRF** — `reject_cross_site_post()` runs before every admin request and checks `Sec-Fetch-Site`, then `Origin`.
- **Admin response headers** — `protect_admin_page()` forbids framing (clickjacking) and caching (the page contains tokens) for every `/admin` response.
- **Attack tests** — `tests/test_attacks.py` checks every route in `url_map`; a route that needs no password must be added to `PUBLIC` there, or the test fails.
- **Concurrency** — one gunicorn worker with threads (the sync lock, `tokens.yaml` lock and last-pull lock are in memory). Change `tokens.yaml` only through `edit_tokens()`, which holds a lock; `load_tokens()` returns a copy of a cache keyed on file stat.
- **Atomic file writes** — `storage.atomic_write_text()` writes via temp file + `os.replace` to avoid partial writes.
- **Config name validation** — `sanitize_config_name()` enforces `.json` extension, no path traversal, no dot-prefixed segments; `/` denotes subfolders (`home/phone.json`).
- **Git sync** — enabled by `CONFIG_REPO_URL`; repo files (`repo_files()`) are read-only in the GUI, everything else in `data/configs/` is a local file the GUI fully manages. All JSON must parse before anything is written. Triggered by signed webhook, polling, startup and the GUI button. Assumes a single process.
- **No pull limit** — `/sub` is deliberately not throttled; rate limiting belongs in front of the app (Cloudflare). A `min_pull_interval` left in an old `tokens.yaml` is ignored.
- **Subscriptions and people** — each key under `users` in `tokens.yaml` is one subscription (the GUI calls it 訂閱); the optional `owner` field is the person, used only for grouping in the GUI.
- **QR import** — `admin.import_url()` builds `sing-box://import-remote-profile?url=…#name`; `/admin/users/<name>/qr` renders it with segno (contains the token, never cached).
- **ETag-based caching** — subscription responses use SHA-256 of the raw file as ETag; clients can send `If-None-Match` for 304 responses.
- **Admin auth** — HTTP Basic Auth, username always `admin`, password from `ADMIN_PASSWORD` env var. Uses `secrets.compare_digest` for timing-safe comparison.
- **Token generation** — `secrets.token_urlsafe(64)` for user tokens.

### Data Flow

1. Admin creates/uploades JSON configs in the GUI → stored in `data/configs/`
2. Admin creates users with a config binding → stored in `data/tokens.yaml`
3. Client fetches `GET /sub?u=<username>&t=<token>` → validated against `tokens.yaml` → returns the bound JSON config

### Dependencies

- Python 3.15 (hard-pinned in `pyproject.toml` and `.python-version`)
- Flask 3.1, gunicorn, PyYAML, python-dotenv, segno (QR codes)
- Dependency management: `uv` (astral-sh), with `uv.lock` for reproducible builds