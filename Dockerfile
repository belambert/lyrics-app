FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1

# dependencies first, so code changes don't reinstall them
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev

# no desktop app in the cloud, so read playback from the Web API
ENV HOST=0.0.0.0 PORT=8080 NO_BROWSER=1 PLAYER=web-api CACHE_DIR=/data
EXPOSE 8080
CMD ["uv", "run", "--no-sync", "lyrics"]
