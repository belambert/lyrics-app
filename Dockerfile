FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1

# dependencies first, so code changes don't reinstall them
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev

ENV HOST=0.0.0.0 PORT=8080 NO_BROWSER=1 CACHE_DIR=/data
EXPOSE 8080
CMD ["uv", "run", "--no-sync", "lyrics"]
