FROM ghcr.io/astral-sh/uv:python3.15-trixie-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

# 同步 config repo 需要 git
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 先安裝鎖定的依賴，提升 Docker build cache 命中率
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# 再複製應用程式原始碼
COPY . .

EXPOSE 8000

# 限流與同步狀態存在記憶體，只能用 1 個 worker；以多執行緒同時處理請求
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "8", "main:app"]
