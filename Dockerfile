# Pândar: one image for the saved browser and every service around it.
# Chromium, a virtual display and noVNC for the private browser page, plus the Pândar package.
ARG PYTHON=docker.io/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

# Build stage: resolve exactly uv.lock into /app/.venv. Nothing from this stage but the venv is kept.
FROM ${PYTHON} AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.4@sha256:d0a6eca6c669dc7e9c51218707b8438a3d30402733d739dcc00adb3e213e8f5c /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_NO_CACHE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY emag_monitor ./emag_monitor
COPY pwa ./pwa
COPY handoff ./handoff
COPY watchlist.example.json buy-targets.example.json ./
# Editable install: the package runs from /app, so a checkout mounted over /app/emag_monitor takes effect.
RUN uv sync --frozen --no-dev

FROM ${PYTHON}
RUN apt-get update \
 && apt-get install -y --no-install-recommends chromium xvfb x11vnc novnc fonts-liberation fonts-dejavu-core libatomic1 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# HOME=/data: every default path (~/.config/emag-monitor, ~/.local/state/emag-monitor) lands on the data volume.
RUN useradd --uid 1000 --home-dir /data --create-home --shell /usr/sbin/nologin pandar
COPY --from=build /app /app
WORKDIR /app
ENV PATH=/app/.venv/bin:$PATH HOME=/data DISPLAY=:99 PYTHONUNBUFFERED=1 TZ=Europe/Bucharest
USER pandar
LABEL org.opencontainers.image.title="Pândar" \
      org.opencontainers.image.description="Self-hosted lookout for eMAG prices" \
      org.opencontainers.image.source="https://github.com/zandaulion/pandar" \
      org.opencontainers.image.licenses="MIT"
CMD ["pandar-browser", "--config", "/data/.config/emag-monitor/handoff.json", "--display-services"]
