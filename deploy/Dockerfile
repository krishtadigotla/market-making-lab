# Replay-only public host. Build context: the repository root.
#   docker compose -f deploy/compose.yaml up -d --build
# Targets: `app` (Python replay server), `caddy` (TLS proxy + the built web app).

# --- web: build the terminal (needs DESIGN.md for tokens) ---
FROM node:24-slim AS web
WORKDIR /src
COPY DESIGN.md ./
COPY web/package.json web/package-lock.json web/
RUN cd web && npm ci --no-audit --no-fund
COPY web/ web/
RUN cd web && npm run build

# --- app: mmlab replay server ---
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY mmlab/ mmlab/
COPY config/ config/
# The committed fixture is the fallback content when no recordings are mounted.
COPY fixtures/sessions/ /data/sessions/
RUN useradd --system --uid 10001 mmlab && chown -R mmlab /data
USER mmlab
EXPOSE 8765
CMD ["python", "-m", "mmlab.ops.demo", "--sessions", "/data/sessions", "--host", "0.0.0.0", "--port", "8765", "--trusted-proxy", "172.30.0.2"]

# --- caddy: TLS, static web app, reverse proxy to app ---
FROM caddy:2 AS caddy
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=web /src/web/dist /srv
