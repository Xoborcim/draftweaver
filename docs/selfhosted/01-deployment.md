# Homelab deployment design (Docker Compose)

Target: a Linux host (Debian/Ubuntu/Proxmox VM or similar) with Docker Engine 24+, Compose v2 and Tailscale installed on the host. No public ports.

## Services

| Service | Image | Purpose | Network | Restart | Health check |
| --- | --- | --- | --- | --- | --- |
| `postgres` | `postgres:17` (pinned digest at implementation) | Central database | `backend` (internal only) | `unless-stopped` | `pg_isready -U riftlab` every 10 s |
| `api` | `riftlab-server` (built from this repo) | FastAPI: auth, reads, job submission | `backend` + published to the **Tailscale IP only** | `unless-stopped` | `GET /v1/health` (no auth, reports DB reachability) |
| `worker` | same image, `riftlab worker` | Scheduler, Riot client, sync, derive, validation | `backend` only (outbound internet for Riot and Data Dragon) | `unless-stopped` | heartbeat row updated every 15 s; `riftlab worker --check` |
| `backup` | same image, `riftlab backup --daemon` | Scheduled `pg_dump` and verification | `backend` | `unless-stopped` | last successful backup younger than 26 h |

Optional, deferred: a reverse proxy is unnecessary on a tailnet. TLS comes from `tailscale serve` (HTTPS with a tailnet certificate) in front of `api`, or `tailscale cert` mounted into the API.

## Volumes and paths

| Volume | Mounted at | Contents |
| --- | --- | --- |
| `pgdata` | `/var/lib/postgresql/data` | Database files |
| `/srv/riftlab/backups` (bind) | `/backups` in `backup` | Dumps and manifests. **Separate disk or dataset from `pgdata`** |
| `/srv/riftlab/secrets` (bind, read-only, mode 700) | `/run/secrets` via Compose secrets | `riot_api_key`, `postgres_password`, `token_pepper` |
| `ddragon` | `/data/ddragon` in `api` and `worker` | Data Dragon cache |
| `imports` (bind, read-only) | `/imports` | SQLite archives offered for import |

## Configuration (`.env`, no secrets)

```
RIFTLAB_PUBLIC_URL=https://riftlab.<tailnet>.ts.net
RIFTLAB_BIND=100.x.y.z:8443          # Tailscale address of the host; never 0.0.0.0
RIFTLAB_REGION_DEFAULT=americas
RIFTLAB_PLATFORM_DEFAULT=NA1
RIFTLAB_RATE_LIMITS=personal          # 20/1s and 100/120s per region unless Riot headers report otherwise
RIFTLAB_BACKUP_RETENTION=daily:14,weekly:8,monthly:6
RIFTLAB_LOG_LEVEL=info
```

Secrets are Compose `secrets:` files, never environment variables (so they do not appear in `docker inspect` or crash dumps), and never baked into images.

## Compose sketch (final file produced in milestone M1)

```yaml
services:
  postgres:
    image: postgres:17
    environment: { POSTGRES_USER: riftlab, POSTGRES_DB: riftlab, POSTGRES_PASSWORD_FILE: /run/secrets/postgres_password }
    secrets: [postgres_password]
    volumes: [pgdata:/var/lib/postgresql/data]
    networks: [backend]
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U riftlab"], interval: 10s, retries: 6 }
    restart: unless-stopped
  api:
    image: riftlab-server:${RIFTLAB_VERSION}
    command: ["riftlab-server", "api"]
    ports: ["${RIFTLAB_BIND}:8443"]
    depends_on: { postgres: { condition: service_healthy } }
    secrets: [postgres_password, token_pepper]          # no Riot key in the API container
    networks: [backend]
    healthcheck: { test: ["CMD", "riftlab-server", "health"], interval: 15s }
    restart: unless-stopped
  worker:
    image: riftlab-server:${RIFTLAB_VERSION}
    command: ["riftlab-server", "worker"]
    secrets: [postgres_password, riot_api_key]          # the only container holding the key
    networks: [backend, egress]
    restart: unless-stopped
  backup:
    image: riftlab-server:${RIFTLAB_VERSION}
    command: ["riftlab-server", "backup", "--daemon"]
    volumes: ["/srv/riftlab/backups:/backups"]
    secrets: [postgres_password]
    networks: [backend]
    restart: unless-stopped
networks:
  backend: { internal: true }
  egress: {}
volumes: { pgdata: {}, ddragon: {} }
secrets:
  riot_api_key: { file: /srv/riftlab/secrets/riot_api_key }
  postgres_password: { file: /srv/riftlab/secrets/postgres_password }
  token_pepper: { file: /srv/riftlab/secrets/token_pepper }
```

Note that the API container does not receive the Riot key. Only the worker does, and the worker publishes no ports.

## Host checklist

1. Install Tailscale; enable MagicDNS and HTTPS certificates; restrict the tailnet ACL so only the group's devices can reach `tag:riftlab:8443`.
2. Host firewall: deny inbound except SSH (tailnet only) and 8443 on `tailscale0`.
3. Create `/srv/riftlab/{secrets,backups}`, owned by root, mode 700; store the key in `secrets/riot_api_key` (mode 600).
4. `docker compose up -d`, then `docker compose exec api riftlab-server admin create` to create the administrator and print a one-time invitation.
5. Import the existing archive (document 02), then run the backup verification once.

## Upgrades and rollback

Images are tagged by release (`riftlab-server:0.5.0`). An upgrade runs `backup --pre-migration`, then `migrate`, then restarts `api` and `worker`. Rollback restores the pre-migration dump into a new database, points the stack at the previous tag, and keeps the failed database for inspection (document 05).
