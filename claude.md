# ProbeHub

ProbeHub collects JSON data from client machines and stores it centrally.

- **probe** (client): a small pure-Python collector that runs on client machines,
  gathers data, and sends it to the hub as JSON over HTTP.
- **hub** (backend): a Python API that receives probe data and saves it to PostgreSQL.

```
 client machine                 VPS (public)              this machine (hub host)
┌──────────────┐  HTTP POST   ┌──────────────┐  autossh   ┌──────────────┐  SQL   ┌────────────┐
│    probe     │ ───────────▶ │ <vps-ip>:8100│ ◀───────── │     hub      │ ─────▶ │ PostgreSQL │
│ (stdlib only)│  /api/v1/data│ (sshd -R)    │  reverse   │ 127.0.0.1:8100│ JSONB │ db probehub│
└──────────────┘              └──────────────┘  tunnel    └──────────────┘        └────────────┘
```

The hub only listens on `127.0.0.1:8100`. It is published on the VPS by a reverse SSH tunnel
(`-R 8100:localhost:8100`), kept alive by autossh under systemd. See **Deployment** below.

## Layout

```
probehub/
├── probe/                  # client, stdlib only (no third-party deps)
│   ├── pyproject.toml
│   ├── src/probe/
│   │   ├── collector.py    # one collector per category -> dict
│   │   ├── sender.py       # POSTs the envelope to the hub (urllib)
│   │   └── cli.py          # `python -m probe` entry point
│   └── tests/
├── hub/                    # backend API
│   ├── pyproject.toml
│   ├── src/hub/
│   │   ├── config.py       # settings from env / .env
│   │   ├── db.py           # Postgres store + schema
│   │   ├── schemas.py      # request/response models
│   │   ├── guard.py        # ASGI middleware: optional bearer token + body-size limit
│   │   ├── main.py         # FastAPI app
│   │   ├── portal.py       # paste portal app (`python -m hub.portal`, 127.0.0.1:8110)
│   │   ├── paste.py        # paste portal: classifies pasted text/JSON/image/file
│   │   └── static/index.html  # paste page (one box, paste or drop only)
│   └── tests/
├── deploy/                 # example systemd units for the VPS tunnels (hub, portal)
├── .env.example            # copy to .env (gitignored), holds DB credentials
├── ecosystem.config.js     # pm2 config: `probehub-hub` and `probehub-portal`
├── claude.md
└── README.md
```

## Data contract

`POST /api/v1/data` with this JSON envelope:

```json
{
  "probe_id": "laptop-01",
  "category": "system",
  "collected_at": "2026-11-11T16:45:00Z",
  "data": { "...": "any JSON object" }
}
```

- `probe_id`: string of 1–128 characters. Defaults to the client's hostname.
- `category`: what kind of data this is (`system`, `screenshot`, `all`, or `paste.*` from the portal). Required. Lowercase slug,
  1–64 characters, matching `^[a-z0-9][a-z0-9_.-]{0,63}$`. The hub stores it in its own indexed column.
- `collected_at`: ISO-8601 datetime. Include a timezone.
- `data`: any JSON object. The hub doesn't check what's inside it.

The hub replies `201 {"id": <int>, "received_at": "<datetime>"}`.
`GET /health` returns `200` when the DB is reachable and `503` when it isn't.

Storage is a single table, `probe_data`, with columns `id`, `probe_id`, `category`, `collected_at`, `received_at`, `payload JSONB` and a nullable `content TEXT` (paste data; probe rows have `content` NULL). The schema is created on hub startup with `CREATE TABLE IF NOT EXISTS`, plus idempotent
`ALTER TABLE ... ADD COLUMN IF NOT EXISTS` migrations for older tables.

On the probe, each category has a collector function registered in `COLLECTORS` in
`probe/src/probe/collector.py`. Default is `system` (host metrics only, so no screenshot is taken unless asked). `all` (system metrics + a `screenshot` key in one payload) is opt-in. Single-purpose: `system` (host metrics) and `screenshot`
(base64 PNGs of every connected display as an `images` array, one per monitor, main first, via `screencapture` on macOS and `gnome-screenshot`/`import` on Linux;
unsupported platforms return `{"error": ..., "platform": ...}` rather than raising). To add one,
write a function that returns a dict and register it. Binary data such as images goes in as
base64 strings.

## Deployment (published on the VPS)

Status: **live**. Hub at `http://<vps-ip>:8100`, paste portal at `http://<vps-ip>:8110`
(plain HTTP, **no auth**, by decision; see warnings below).

| Piece | How it runs | Survives reboot via |
|-------|-------------|---------------------|
| Hub | pm2 app `probehub-hub` on `127.0.0.1:8100` | `pm2 save` + `pm2-<user>` systemd unit |
| Tunnel | `probehub-tunnel.service` (autossh, `-R 8100:localhost:8100`, `Restart=always`) | `systemctl enable` |
| PostgreSQL | local, `127.0.0.1:5432` only | `postgresql.service` |
| Portal | pm2 app `probehub-portal` (`python -m hub.portal`) on `127.0.0.1:8110` | `pm2 save` + `pm2-<user>` systemd unit |
| Portal tunnel | `probehub-portal-tunnel.service` (autossh, `-R 8110:localhost:8110`, `Restart=always`) | `systemctl enable` |

Setup, once:

1. **VPS:** sshd needs `GatewayPorts yes` (or `clientspecified`). Open the port: `sudo ufw allow 8100/tcp`
   (and in the provider's web firewall if there is one). Port 8000 stays reserved for the primebuild
   nginx `/api/` route, and the VPS ports 80, 443, 9090-9092 and 11436 are already in use.
2. **Hub host:** put `HUB_PORT=8100` in `.env`; `pm2 start ecosystem.config.js && pm2 save`.
3. **Tunnel:** install `deploy/probehub-tunnel.service.example` as `/etc/systemd/system/probehub-tunnel.service`
   (set `<vps-ip>`), then `sudo systemctl enable --now probehub-tunnel`.
4. **Probes:** `PROBEHUB_URL=http://<vps-ip>:8100 python -m probe --interval 60`.
5. **Portal:** on the VPS `sudo ufw allow 8110/tcp`; on the hub host install
   `deploy/probehub-portal-tunnel.service.example` as `/etc/systemd/system/probehub-portal-tunnel.service`
   (set `<vps-ip>`), then `sudo systemctl daemon-reload && sudo systemctl enable --now probehub-portal-tunnel`.

Quick checks:

```bash
curl -i http://<vps-ip>:8100/health            # hub:    200 {"status":"ok","db":"ok"}
curl -i http://<vps-ip>:8110/health            # portal: the same
systemctl is-active probehub-tunnel probehub-portal-tunnel          # active, active
systemctl is-enabled probehub-tunnel probehub-portal-tunnel pm2-<user> postgresql   # all enabled
journalctl -u probehub-portal-tunnel -b --no-pager | tail
pm2 ls                                         # probehub-hub, probehub-portal online
```

Stop publishing: on the hub host `sudo systemctl disable --now probehub-tunnel` (hub) or
`probehub-portal-tunnel` (portal), or on the VPS `sudo ufw delete allow <port>/tcp`.

### Restart and reconnect

| Event | What brings it back |
|-------|---------------------|
| SSH connection or autossh dies | systemd `Restart=always`, 10 s delay. Tested on the portal tunnel: back in about 11 s |
| Network drop | ssh gives up after about 90 s (`ServerAliveInterval 30` x 3), then retries every 10 s |
| App crash or restart | pm2 restarts it |
| Hub host reboot | enabled systemd units start the tunnels; `pm2 resurrect` starts the apps |

- After any change to the pm2 app list, run `pm2 save`, or the change is lost on reboot.
- If the hub host dies without closing its connection, the VPS may keep the port reserved, and the new
  tunnel keeps retrying until it is freed. `ClientAliveInterval 30` and `ClientAliveCountMax 3` in the
  VPS `sshd_config` free it after about 90 s.
- Startup runs schema statements only when the table is out of date, because `ALTER TABLE` waits for
  every open transaction on `probe_data`. A reader that stayed "idle in transaction" once kept the hub
  from listening for hours after a reboot. A real migration now gives up after 10 s and pm2 retries it.

**Warnings**

- Both endpoints are **open to the internet with no authentication**, and traffic is **unencrypted HTTP**.
  Anyone who finds the address can insert rows. Don't send sensitive data or photos until
  `HUB_API_TOKEN` is set (T8) and TLS is in place (T9b).
- `HUB_API_TOKEN` does not cover the paste portal: anyone with its address can store content and fill
  the disk. Do not paste passwords or keys.
- DB access: the hub connects over the local Unix socket as the OS user
  (`DATABASE_URL=postgresql:///probehub?host=/var/run/postgresql` in `.env`), so no DB password is needed.
  The `biswa` role also has a password for TCP clients (DBeaver, psql); it lives outside the repo.
- Real values (VPS IP, DB password, tokens) are never committed. The repo is public.

## Configuration

The hub reads its settings from environment variables, or from `.env` at the repo root:

| Var            | Default                                       | Notes                               |
|----------------|-----------------------------------------------|-------------------------------------|
| `DATABASE_URL` | `postgresql://biswa@127.0.0.1:5432/probehub`  | code default. In `.env` use `postgresql:///probehub?host=/var/run/postgresql` (socket, no password) or `postgresql://biswa:<pw>@127.0.0.1:5432/probehub` (URL-encode special chars, e.g. `@` -> `%40`) |
| `HUB_HOST`     | `127.0.0.1`                                   | keep `127.0.0.1`: the VPS tunnel reaches it locally, so nothing else needs to bind publicly |
| `HUB_PORT`     | `8100`                                        | 8000 is reserved for primebuild's nginx `/api/` |
| `HUB_API_TOKEN` | *(empty)*                                    | empty = open endpoint, no auth (current choice). If set, probes must send `Authorization: Bearer <token>` |
| `HUB_MAX_BODY_BYTES` | `10485760`                               | requests over this get `413`; 10 MiB; raise it further if photos need it |
| `PORTAL_HOST`  | `127.0.0.1`                                   | paste portal bind address; keep it local, the tunnel publishes it |
| `PORTAL_PORT`  | `8110`                                        | paste portal port |

The probe takes CLI flags, or env vars as a fallback: `--hub-url` / `PROBEHUB_URL`
(default `http://127.0.0.1:8100`), `--probe-id` / `PROBE_ID`, `--token` / `PROBEHUB_TOKEN` (prefer the env var), `--category` (default `system`), `--interval` (seconds; 0 = send once),
and `--dry-run` (print the envelope instead of sending it).

## Commands

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e "hub[dev]" -e probe        # dev setup (both packages + pytest)
cp .env.example .env                       # then set the real DB password

python -m hub                              # run hub in the foreground (dev)
pm2 start ecosystem.config.js              # run hub and portal as services (probehub-hub, probehub-portal)
pm2 logs probehub-hub                      # hub logs; restart after code/.env changes
python -m hub.portal                       # run the paste portal in the foreground (dev), http://127.0.0.1:8110
python -m probe                            # collect system metrics + send once
python -m probe --category all             # system metrics + screenshot, send once
python -m probe --interval 60              # send every 60 s
python -m probe --category screenshot      # capture the screen, send as base64 PNG
python -m probe --dry-run                  # print the JSON envelope, don't send

python -m pytest hub/tests probe/tests     # run tests
```

### Shipping the probe

```bash
python3 probe/build_pyz.py --hub-url <url> -o dist/probe.pyz   # builds a single-file .pyz with the hub URL baked in, so it runs with no flags
python3 dist/probe.pyz service install|uninstall|status        # install: registers a launchd LaunchAgent that runs on login and on an interval; uninstall: removes it; status: reports whether it's loaded
```

macOS-only for now. The probe default changed from `all` to `system`, so screenshots are opt-in.
Already-installed services keep sending screenshots until the probe is rebuilt (`probe/build_pyz.py`) and
`service install` is run again.

## Paste portal

A web page for putting content into the hub's DB by hand. It is a separate service from the hub:
`python -m hub.portal` (pm2 app `probehub-portal`), listening on `127.0.0.1:8110` (`PORTAL_HOST` / `PORTAL_PORT`).
Published at `http://<vps-ip>:8110`. The public hub on 8100 has neither the page nor the paste endpoint.

- `GET /`: one big box, no submit button. Paste or drag-and-drop only; typing is ignored. The box clears
  only after the item is saved. A failed item is retried on click; Escape discards it.
- `GET /health`
- `POST /api/v1/paste`: raw bytes body with a `Content-Type`, optional URL-encoded `X-Filename` header.
  Empty body -> `422`; over `HUB_MAX_BODY_BYTES` -> `413`; success -> `201 {"id", "received_at"}`. No auth.

Stored as `probe_data` rows with `probe_id` `web-ui`. The data goes in `content`; `payload` holds only `{kind, mime, bytes, filename, encoding}`.

| category | content |
|----------|---------|
| `paste.text` | text, as is |
| `paste.json` | JSON text, as is |
| `paste.image` | base64 |
| `paste.file` | base64 |

Reading the content:

```bash
psql "<DATABASE_URL>" -c "select id, category, left(content, 80) from probe_data where probe_id='web-ui' order by id;"
psql -Atc "select content from probe_data where id=<id>" "<DATABASE_URL>" | base64 -d > file.png   # image row -> file
```

Publishing is set up once; see *Deployment* above.

## Conventions

- The probe must stay **stdlib-only** so it can be copied onto any machine that has Python 3.10+
  without needing pip.
- The hub API runs as a service under **pm2** (`probehub-hub`). Don't use nohup or ad-hoc background runs.
- Never commit secrets. `.env` is gitignored; only `.env.example` gets committed.
- Don't hardcode hosts or URLs. Everything that changes between local and the VPS goes in config.
- Development is task-based. Work through the task list below and update each task's status as you go.

## Design analysis (Socratic)

The questions below were asked of the original instruction before development started.

1. **What is being asked?** A client (probe) sends JSON to a backend (hub), and the hub stores it in a DB.
   It runs locally for now. Later the hub moves behind a VPS port so remote clients can reach it.
2. **What exactly does the probe collect?** *Not specified.* → Assumption: basic host metrics
   (hostname, OS, CPU count, load, memory, disk, uptime). The hub accepts any JSON object as `data`,
   so the collected data can change without changing the hub.
3. **What does "pure Python" mean for the probe?** → Assumption: standard library only, with zero pip deps.
4. **How should JSON be stored?** → In a PostgreSQL `JSONB` column. `probe_id` and the timestamps are
   kept in their own columns so data can be filtered by client or time.
5. **Which DB, and where is "external sss"?** *Unclear* (external SSD? external server?). → It is
   the local PostgreSQL 18 on `127.0.0.1:5432`, database `probehub`, user `biswa`. The location is
   only set by `DATABASE_URL`, so moving the DB later is a config change. **Resolved:** local DB.
6. **Do the credentials `biswa` / `biswa` work?** No: the role existed with a different password.
   **Resolved:** the hub uses the Unix socket (no password), and `biswa` got a new password for TCP clients.
7. **What changes when the hub moves to the VPS?** Config plus a reverse tunnel. An endpoint open to the
   internet also needs authentication, TLS, and request-size and rate limits. **Update:** the hub is now public
   with auth deliberately switched off (T8 is built but unset) and no TLS or rate limit yet; see Deployment warnings.
8. **What if the hub is unreachable?** For now the probe logs the error and tries again on the next
   interval. Data from a failed send is lost; local buffering is a Phase 2 task.
9. **How do we know it works?** Unit tests for both sides, plus a local end-to-end run that
   goes probe → hub → row in `probe_data`.

## Tasks

Phase 1: local

- [x] T1 Write claude.md (project overview, Socratic analysis, task list)
- [x] T2 Repo scaffolding: `.gitignore`, `.env.example`, README, pyproject files
- [x] T3 Database: create the `probehub` DB owned by `biswa`, plus the `probe_data` table
- [x] T4 Hub: `POST /api/v1/data`, `GET /health`, settings from env
- [x] T5 Probe: collector, sender, CLI (once / interval / dry-run)
- [x] T6 Tests for the hub and the probe
- [x] T7 Local end-to-end run: probe → hub → DB (verified over the Unix socket)

Phase 2: VPS / remote clients

- [x] T8 Auth: optional shared API token on `/api/*` (`hub/guard.py`). **Currently disabled on purpose**
  (no token in `.env`, endpoint is open). Set `HUB_API_TOKEN` to turn it on before real/sensitive data
- [x] T9a Expose on the VPS as `http://<vps-ip>:8100` via an autossh systemd unit (`probehub-tunnel.service`,
  `-R 8100:localhost:8100`); VPS firewall port 8100 opened. Live, plain HTTP
- [ ] T9b TLS. The VPS's 80 and 443 are taken (80 = existing web tunnel, 443 = sshd), so this needs
  another port, a different front (e.g. Cloudflare) or a DNS-validated cert
- [ ] T9c Full reboot test (hub, portal and both tunnels should come back on their own). The startup stall
  seen after an earlier reboot is fixed; no reboot has been done since the fix
- [x] T10a Request size limit (`HUB_MAX_BODY_BYTES`, 413)
- [ ] T10b Rate limiting
- [ ] T11 Probe offline buffering, so data is resent after the hub comes back
- [x] T12a Hub runs as a pm2 service (`ecosystem.config.js`)
- [ ] T12b Run the probe as a service on client machines (macOS via launchd `service install` done; Linux/systemd still open)
- [x] T14 `category` key in the envelope + per-category collectors on the probe
- [x] T15 `screenshot` category (base64 PNG) on the probe: `python -m probe --category screenshot`.
  macOS (`screencapture`) and Linux (`gnome-screenshot` / ImageMagick `import`); other platforms get
  an `{"error": ..., "platform": ...}` dict. Still open: storing images outside JSONB
  (file/object storage) once volume grows, and raising `HUB_MAX_BODY_BYTES` above 1 MiB for large screens
- [x] T16 Paste portal (local): `python -m hub.portal` on `127.0.0.1:8110`, `POST /api/v1/paste`, `probe_data.content`
- [x] T17 Publish the portal through the VPS (`probehub-portal-tunnel.service`), verified over the public address
- [ ] T13 Read API for the stored data (filter by probe and time range)
