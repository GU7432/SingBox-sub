# SingBox-sub

A small Flask app that serves sing-box JSON configs from `data/configs/` through
token-protected subscription URLs.

It also includes a password-protected web GUI at `/admin` for:

- uploading `.json` config files
- creating a blank `.json` config file
- editing config JSON in the browser
- creating subscriptions with random or custom tokens, grouped by person
- copying subscription URLs, or importing them into sing-box with a QR code
- seeing when, from which IP, and which version each subscription last pulled

## Project Structure

- `main.py` - app entry point
- `singbox_sub/app.py` - Flask app factory and blueprint registration
- `singbox_sub/admin.py` - admin GUI routes
- `singbox_sub/subscription.py` - `/sub` and `/healthz` routes
- `singbox_sub/storage.py` - token/config file loading, saving, and validation
- `singbox_sub/gitsync.py` - one-way config sync from a git repo
- `singbox_sub/routes/webhook.py` - Gitea push webhook
- `singbox_sub/auth.py` - admin auth, client IP, and token helpers
- `singbox_sub/templates/admin.html` - admin page markup
- `singbox_sub/static/admin.css` - admin page styling
- `singbox_sub/pulls.py` - pull limit and last-pull records
- `data/tokens.yaml` - users, tokens, and config bindings
- `data/pulls.json` - last pull of each subscription (time, IP, version)
- `data/configs/` - sing-box JSON config files
- `Dockerfile` - image build
- `docker-compose.yml` - compose deployment example

## Admin GUI

Set `ADMIN_PASSWORD` before opening `/admin`.

The admin username is always:

```text
admin
```

Example local run:

```powershell
$env:ADMIN_PASSWORD = "your-strong-password"
uv run python main.py
```

On bash-like shells:

```bash
ADMIN_PASSWORD=your-strong-password uv run python main.py
```

Then open:

```text
http://localhost:8000/admin
```

If `ADMIN_PASSWORD` is not set, `/admin` returns a setup error and does not show
the GUI.

## Sync configs from Gitea

Set `CONFIG_REPO_URL` to sync configs from a git repo. `/admin` then shows two
blocks: repo files, which are read-only, and local files, which can still be
created, uploaded, edited and deleted. Users can be bound to either. Local files
and users are never written to git.

| Variable | Default | Description |
| --- | --- | --- |
| `CONFIG_REPO_URL` | (off) | HTTPS clone URL, without credentials |
| `CONFIG_REPO_BRANCH` | `main` | Branch to follow |
| `CONFIG_REPO_TOKEN` | | Access token for a private repo |
| `CONFIG_REPO_USERNAME` | `git` | Only needed if the server checks the username |
| `CONFIG_REPO_SUBDIR` | repo root | Only sync this folder |
| `CONFIG_REPO_WEBHOOK_SECRET` | (webhook off) | Shared secret for the webhook |
| `CONFIG_REPO_SYNC_INTERVAL` | `600` | Polling fallback in seconds (minimum 60), `0` to turn off |

1. In Gitea, create an access token with only the `read:repository` permission.
2. Set the variables above and restart. The first sync runs at startup.
3. In the config repo, add a Gitea webhook: URL `https://<your-host>/webhook/gitea`,
   method `POST`, content type `application/json`, the same secret, push events.
4. In `/admin`, bind users to the synced configs. Folders are part of the name,
   for example `home/phone.json`.

How a sync behaves:

- Every `.json` file is synced, including subfolders. Names starting with `.`
  (such as `.gitea/`) and symlinks are skipped.
- If any file is not valid JSON, nothing is changed and `/admin` shows the error.
  Only JSON syntax is checked, not whether sing-box accepts the config.
- A config removed from the repo is deleted. If a user is still bound to it, it
  becomes a local file and is marked in `/admin`.
- Local files are never touched, unless the repo has a file with the same name. The
  repo version then wins, and the local one is first copied to `data/configs-backup/`.
- Clients get the new config on their next pull. The pull limit never delays new content.
- Run a single gunicorn worker (the default).

## Subscription URL

Each entry under `users` in `data/tokens.yaml` is one subscription: a name and token
bound to a JSON config. The optional `owner` groups subscriptions by person in `/admin`.

```yaml
users:
  gfw:
    token: "jfisobndca"
    config: "123.json"
    owner: "Mom"

ip_whitelist: []
min_pull_interval: 1800
pull_limit: 10
```

Each subscription may pull the same content at most `pull_limit` times (default 10)
per `min_pull_interval` seconds (default 1800, `0` turns the limit off). After that it
gets `429` with `Retry-After`. The count restarts when the content changes, so an
updated config is always available at once. Requests without a valid token get `403`
and are not counted or recorded. Both values can be changed in `/admin`.

The subscription URL format is:

```text
http://localhost:8000/sub?u=gfw&t=jfisobndca
```

## Docker

Build and run locally:

```bash
docker build -t singbox-sub .
docker run --rm -p 8000:8000 -e ADMIN_PASSWORD=your-strong-password -v ./data:/app/data singbox-sub
```

## Docker Compose
`docker-compose.yml` has no default password. Put one in a `.env` file next to it,
otherwise compose refuses to start:

```text
ADMIN_PASSWORD=your-strong-password
```

## Reverse proxy

`TRUSTED_PROXY_COUNT` (default `1`) is the number of reverse proxies in front of
the app. It decides which `X-Forwarded-For` entry is used for `ip_whitelist` and the last-pull IP. Use
`0` when the app is exposed directly, and `2` for setups like Cloudflare + nginx.
A wrong value makes the whitelist match the wrong address, or lets clients fake it.

## Notes

- Config filenames must end with `.json` and may contain folders (`home/phone.json`).
- Uploaded and edited configs are validated as JSON before saving.
- The GUI saves JSON with indentation.
- Generated tokens are URL-safe random strings.
