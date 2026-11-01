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
`TOKEN_EXPIRE_HOURS`, `CORS_ORIGINS` (comma separated frontend URLs; unset blocks all cross-origin access), `TRUSTED_PROXIES` (reverse proxies in front of the app, default 1), `ENABLE_DOCS` (set true to publish /docs, off by default), `DB_POOL_MIN`, `DB_POOL_MAX`, `DB_ACQUIRE_TIMEOUT`, `RATE_LIMIT_PER_SESSION` (default 300 requests a minute per signed-in session) and
`RATE_LIMIT_PER_IP` (default 2000 a minute per address).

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
