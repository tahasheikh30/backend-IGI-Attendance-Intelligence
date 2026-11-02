# Production image for the attendance API. Built for a company server: runs as an unprivileged user, ships no
# compilers or test tools, and keeps its configuration in environment variables (see README, Deployment).
#
#   docker build -t igi-attendance-api .
#   docker run -d --name attendance --restart unless-stopped -p 127.0.0.1:8000:8000 \
#     -e DATABASE_URL=postgresql://... -e JWT_SECRET=... -e CORS_ORIGINS=https://attendance.example.com \
#     -v attendance-audit:/audit \
#     --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges igi-attendance-api
#
# Put a reverse proxy (nginx, Caddy, IIS ARR) in front of port 8000 to terminate TLS.

# ---- build stage: install dependencies into a virtualenv (wheels only, so no compiler is needed) -------------
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
COPY requirements.txt .
RUN /opt/venv/bin/pip install --only-binary=:all: -r requirements.txt

# ---- runtime stage ----------------------------------------------------------------------------------------------
FROM python:3.13-slim
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000 \
    AUDIT_ANCHOR_PATH=/audit/heads.jsonl

# A fixed, unprivileged account with no login shell and no home directory contents.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app

COPY --from=build /opt/venv /opt/venv
WORKDIR /srv/app
# Owned by root and read only to the app user: the running process cannot rewrite its own code.
COPY main.py ./
COPY app ./app
COPY assets ./assets

# Where the audit log's head hash is saved on a schedule. Mount a volume here (the database host should not be
# able to write to it); it is the copy that exposes a rewrite of the whole log.
RUN mkdir /audit && chown 10001:10001 /audit
VOLUME /audit

USER 10001:10001
EXPOSE 8000

# Python's own interpreter, so the image needs no curl. /api/health does not touch the database.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8000'), timeout=4).status == 200 else 1)"]

# One worker by default (the login lockout and the result cache are per process). Raise it with
# WEB_CONCURRENCY=N to use more cores; see the README before doing so.
# --proxy-headers is off: the app reads X-Forwarded-For itself, counting TRUSTED_PROXIES hops from the right.
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT} --no-server-header --no-proxy-headers"]
