# Replay-only public host

The public copy of the lab is **replay only** (eng check D10, `docs/designs/v2-eng-check.md`). It has:
- no live feed, no recording, no login and no write routes;
- the web terminal, which replays recorded sessions.

Live hosting with visitor sandboxes and an owner login is a later slice (see TODOS.md).

```
Internet ──443──> caddy (TLS, static web app) ──/api/*──> app (mmlab.ops.demo, 0.0.0.0 on the private compose network only)
```

## Provision (one small VPS)
1. **Size the server.** Any provider; Linux with Docker Engine and the compose plugin. Use about 20 GB of disk. Size the RAM from the load test (below).
2. **Sync the clock.** Install chrony and enable it.
3. **Point DNS.** Point your domain's A/AAAA record at the server, and open ports 80 and 443.
4. **Start it:**
   ```
   git clone <repo> && cd <repo>
   MMLAB_DOMAIN=lab.example.com docker compose -f deploy/compose.yaml up -d --build
   ```
   Caddy gets a certificate automatically. Without `MMLAB_DOMAIN` it serves `https://localhost` with a local CA (for testing).
5. **Check it:**
   ```
   curl https://lab.example.com/api/health
   ```
   It returns 200 with `"ok": true`, or 503 if there is nothing to replay.

## Recordings
- **Starting content.** The `sessions` volume starts with the committed fixtures.
- **Adding a recording.** To add one made locally with `mmlab record`, copy it in and restart. Seek indexes are built at startup, before the app accepts visitors (D9):
  ```
  docker compose -f deploy/compose.yaml cp sessions/<id> app:/data/sessions/
  docker compose -f deploy/compose.yaml restart app
  ```
  The restart takes longer while a new index builds (about 0.55 s per recorded minute on a laptop; measure on the VPS, D15).

## Limits (D5, D13)
- **Per IP:** 4 streams. Every demo stream is one replay, so one visitor can hold at most 4 of the 10 slots.
- **In total:** 10 concurrent replays.
- **Beyond a limit:** a visitor's stream is closed with code 1013 and a reason.
- **Changing them:** edit the app `command` in compose: `--per-ip`, `--max-replays`. `--per-ip` must be between 1 and `--max-replays`, or the app refuses to start; if you lower `--max-replays` below 4, lower `--per-ip` with it.
- **Real IPs (D12):** the app trusts `X-Forwarded-For` only from caddy (172.30.0.2), and Caddy sets that header from the real peer.

## Before announcing the link
- **Uptime alert (D14).** Point an external uptime monitor (any service you like) at `https://<domain>/api/health` with email alerts.
- **Load test (D15).** 10 replays at `speed=64` over the busiest 10 minutes of the 2-hour recording, from at least 3 addresses (4 per address), plus an 11th stream that must be refused with 1013. Pass: p99 frame lag under 1 s for 1x viewers, and memory within the VPS. Otherwise lower `--max-replays` (and `--per-ip` if it would exceed it), and record the numbers in `docs/designs/v2-eng-check.md`.
- **Index build time (D15).** Time the index build of the 2-hour recording on the VPS.

## Logs
Logs are capped at 10 MB × 3 files per container. To follow them:
```
docker compose -f deploy/compose.yaml logs -f
```
