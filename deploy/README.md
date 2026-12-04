# Xiaobai Family iOS OTA — Deployment Guide

## Quick Start with Docker Compose

1. Prepare directories and secrets on your Linux server / NAS (e.g. Unraid, Synology, Debian/Ubuntu):
   ```bash
   mkdir -p /opt/xiaobai-ota/data /opt/xiaobai-ota/secrets
   cp .env.example /opt/xiaobai-ota/secrets.env
   chmod 600 /opt/xiaobai-ota/secrets.env
   ```
   Edit `/opt/xiaobai-ota/secrets.env` and set strong random values for:
   - `OTA_HMAC_SECRET` (`openssl rand -hex 32`)
   - `OTA_ADMIN_TOKEN` (`openssl rand -hex 32`)
   - `OTA_FAMILY_PIN` (e.g., 6-digit family PIN)
   - `OTA_OWNER_PIN` (stronger owner PIN)

2. Build the server image and copy static `portal/` & `notify/` assets:
   ```bash
   docker build -t xiaobai-ota:1.1.0 ./server
   cp -r ./portal /opt/xiaobai-ota/portal
   cp -r ./notify /opt/xiaobai-ota/notify
   ```

3. Update host IPs and domains in `deploy/compose.yaml`, then start the container:
   ```bash
   docker compose -f deploy/compose.yaml up -d
   ```

## Host Port Binding

- Bind container port `8080` strictly to private interfaces (LAN IP, Tailscale IP, and `127.0.0.1` — **never `0.0.0.0`**) so `/api/v1/admin/*` and `/api/v1/publish` are never exposed directly to the public Internet.
- Default example port: `18820`.

## Recommended Reverse Proxy & Dual-Channel Ingress

Apple's `itms-services://` (`itunesstored`) requires valid **HTTPS with a publicly trusted TLS certificate** (e.g. Let's Encrypt) and cannot send browser cookies when fetching `manifest.plist` or `.ipa` files.

Recommended 4-channel setup (see snippet templates in `deploy/`):
1. **LAN HTTPS** (`https://ota.example.com`): Internal reverse proxy (`deploy/nginx-lan.conf.snippet`). Admin & large IPA upload enabled (`client_max_body_size 2g`).
2. **Tailscale HTTPS** (`https://ota-t.example.com`): Private mesh VPN ingress (`deploy/npm-tailscale-advanced.conf.snippet`). Admin & upload enabled for remote travel management.
3. **Public IPv6 HTTPS** (`https://ota.example.com:20000`, optional): High-bandwidth direct home IPv6 ingress (`deploy/npm-public-advanced.conf.snippet`). Must block `/api/v1/admin/*`, `/api/v1/publish`, `/docs`, `/redoc`, `/openapi.json` (`403`) and inject `X-XB-Public-Channel: 1`.
4. **Public IPv4 HTTPS** (`https://openota.example.com`): Universal IPv4 ingress via reverse proxy / FRP / VPS tunnel (`deploy/nginx-frp.conf.snippet`). Must also block admin/publish/docs (`403`) and inject `X-XB-Public-Channel: 1`.

## Optional Notifications (Telegram / Bark / Webhook)

- Mount read-only secret files (`telegram-token`, `telegram-chat-id`) to `/run/xb-tg/` or configure `OTA_TG_BOT_TOKEN` / `OTA_TG_CHAT_ID` / `OTA_BARK_URL` / `OTA_WEBHOOK_URL` in `secrets.env`.
- Notification delivery is strictly fail-safe: network errors never fail an app release.

## Backup & Rollback

- Periodically snapshot `/opt/xiaobai-ota/data/ota.db` via SQLite online backup (`sqlite3 ota.db ".backup 'ota.db.bak'"`) along with `/opt/xiaobai-ota/data/artifacts/`.
- For application release rollbacks, use `xb-ota rollback <slug> --to-build <N>` or `ops/xb-ota-rollback.py` (instant pointer switch, zero binary deletion).
