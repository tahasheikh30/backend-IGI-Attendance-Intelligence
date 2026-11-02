# IGI Attendance System, backend

FastAPI service that imports attendance exports (.xlsx), stores them in PostgreSQL and serves the
dashboards and PDF reports.

## Layout

```
main.py                 thin entrypoint: configure logging, build the app
app/
  config.py             Settings, the only place that reads the environment
  container.py          composition root: builds and wires every object
  factory.py            create_app(): middleware, routers, error handlers
  exceptions.py         AppError hierarchy (one HTTP status each)
  core/                 database pool, schema, clock, logging, http helpers
  domain/               pure business rules, no I/O (access, attendance codes,
                        pay periods, windows, scoring, trends, stats)
  repositories/         all SQL, behind a UnitOfWork (one transaction)
  services/             use cases: auth, users, directory, analytics, periods,
                        ingest, uploads
  reports/              PDF generation (PdfReport template + components)
  middleware/           security headers, rate limit, error handling
  api/                  routers, request schemas, dependencies, error mapping
  cli/bootstrap_admin   create the first admin account
tests/
```

Dependencies point inward: `api` -> `services` -> `domain` / `repositories` -> `core`.
Domain code never touches the database or HTTP, so it is unit tested with plain objects.

## Running

```
pip install -r requirements.txt
DATABASE_URL=postgresql://... uvicorn main:app
DATABASE_URL=postgresql://... python -m app.cli.bootstrap_admin   # first admin
```

Settings come from environment variables (see `app/config.py`): `DATABASE_URL`, `JWT_SECRET` (at least 32 characters),
`TOKEN_EXPIRE_HOURS`, `AUDIT_ANCHOR_PATH`, `AUDIT_ANCHOR_INTERVAL_MINUTES`, `CORS_ORIGINS` (comma separated frontend URLs; unset blocks all cross-origin access), `TRUSTED_PROXIES` (reverse proxies in front of the app, default 1), `ENABLE_DOCS` (set true to publish /docs, off by default), `DB_POOL_MIN`, `DB_POOL_MAX`, `DB_ACQUIRE_TIMEOUT`, `RATE_LIMIT_PER_SESSION` (default 300 requests a minute per signed-in session) and
`RATE_LIMIT_PER_IP` (default 2000 a minute per address).

## Deploying on a company server

The target is a company server. Render (`render.yaml`, `Procfile`) is only a temporary place to try the app while it is
being developed.

**Docker.** The `Dockerfile` builds a small image that runs as an unprivileged user (uid 10001), with no compilers or
test tools, and a health check on `/api/health`.

```
docker build -t igi-attendance-api .
docker run -d --name attendance --restart unless-stopped -p 127.0.0.1:8000:8000 \
  -e DATABASE_URL=postgresql://... -e JWT_SECRET=$(openssl rand -hex 32) \
  -e CORS_ORIGINS=https://attendance.company.example -e TRUSTED_PROXIES=1 \
  -v attendance-audit:/audit \
  --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges igi-attendance-api
```

- **TLS and the reverse proxy.** The container speaks plain HTTP on port 8000, bound to the host's loopback above. Put
  nginx, Caddy or IIS in front of it to terminate HTTPS, and have it set `X-Forwarded-For`. `TRUSTED_PROXIES` is the
  number of proxies between the browser and the app (1 for a single proxy). Set it correctly: a wrong value lets a
  client pick its own address and sidestep the login lockout and rate limits.
- **Keep `JWT_SECRET` stable.** Changing it signs everyone out. Store it in the server's secret store, not in the image.
- **Workers.** One worker by default. The login lockout and result cache are per process, so with `WEB_CONCURRENCY=N`
  each worker keeps its own. Measure before raising it (see Capacity).
- **Database.** PostgreSQL, reachable only from the app server. Back it up; the audit log lives in it.

## Audit log

Sign-ins (success, failure, lockout), account changes (create, update, password reset, delete) and uploads (import,
delete) are recorded in the `audit_log` table, with who, when, from which address and under which request id. It never
stores a password, a password hash or attendance data. An admin entry is saved in the same transaction as the change, so
neither exists without the other.

- `GET /api/audit` lists entries (newest first; `limit`, `offset`, `action`, `actor_id`). Admin only.
- `GET /api/audit/verify` re-computes the hash chain and returns `ok`, `checked`, `firstBadId` and `head`.
- The database refuses `UPDATE` and `DELETE` on the table. Each entry also holds the hash of the one before it, so an
  edit made by bypassing that rule (a database owner, a restored backup) shows up in `verify`.
- **The head hash is saved automatically.** At startup and then every hour (`AUDIT_ANCHOR_INTERVAL_MINUTES`, 0 turns it
  off) the app verifies the whole chain. When the head has changed it logs it and appends a JSON line to
  `AUDIT_ANCHOR_PATH` (the Docker image uses `/audit/heads.jsonl`; mount a volume there). If the chain is broken it logs
  an ERROR (`AUDIT LOG TAMPERING DETECTED`) and records the break in the file. Why it matters: someone with full control
  of the database could rewrite the whole table and every hash, and only a head saved elsewhere exposes that.
  So keep that file where the database administrator cannot change it (a different host or a backup that is not theirs),
  and alert on the ERROR line in your log monitoring. Without a path the head is only logged, which still helps if
  logs are shipped off the server.
- Retention: the table only grows. Decide how long to keep it, and archive rather than delete (deleting breaks the chain
  by design).

## Security checks in CI

Every push and pull request, and weekly, the `security` job runs `pip-audit` (known vulnerabilities in the pinned
dependencies) and `bandit` (static analysis of our code). A finding fails the build. A reviewed false positive is marked
on its line as `# nosec <id> -- <reason>`. The `docker` job builds the image, checks it does not run as root and
that it starts and answers its health check.

## Tests

```
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://... pytest --cov=app --cov=main
```

## Capacity

Dashboard answers (overview, department, employee peers, analytics) are cached in memory and keyed on a
*data version* (newest upload id plus upload count), so every user after the first reads from memory and an
upload or delete makes older answers unreachable at once. Access checks run before the cache is consulted and
the key includes the caller's scope, so one user's cached answer is never served to someone without access.

Measured on a 2 core machine that also ran the load generator and PostgreSQL, with 1,500 employees and 180,000
attendance rows, one uvicorn process, each simulated user loading a page every 2 seconds (a harsher pattern than
real use, which is closer to one page every 10 to 30 seconds):

| Users | Errors | Page requests p50 / p95 / p99, after warm-up |
| --- | --- | --- |
| 50 | none | 33 / 100 / 135 ms |
| 100 | none | 96 / 339 / 610 ms |
| 200 | none | 2.2 s / 3.1 s / 3.4 s (saturated) |

The first seconds of a rush, with everyone signing in at once, are slower (a login is a deliberate 250 ms of
bcrypt work): about 1 s at the 99th percentile for 50 simultaneous logins on that machine. A dedicated server with
more cores does better. Tuning: `uvicorn main:app --workers N` uses more cores; each worker has its own cache,
connection pool (`DB_POOL_MAX`), rate-limit counters and login lockout, so those limits apply per worker.
