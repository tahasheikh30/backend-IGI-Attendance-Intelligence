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
`TOKEN_EXPIRE_HOURS`, `CORS_ORIGINS` (comma separated frontend URLs; unset blocks all cross-origin access), `TRUSTED_PROXIES` (reverse proxies in front of the app, default 1), `ENABLE_DOCS` (set true to publish /docs, off by default), `DB_POOL_MIN`, `DB_POOL_MAX` and `DB_ACQUIRE_TIMEOUT`.

## Tests

```
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://... pytest --cov=app --cov=main
```
