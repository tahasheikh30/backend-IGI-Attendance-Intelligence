# Running the backend on your own server

`Procfile`, `railway.json`, `render.yaml` and `runtime.txt` are read only by those hosts. On a server of your own use these files instead. The frontend side (nginx, headers) is in `deploy/nginx/` of the frontend repository.

1. Install Python 3.13 (the version the Dockerfile and the tests use; `runtime.txt` is not read on a server), create a virtual environment in `/srv/attendance-backend/venv` and `pip install -r requirements.txt`.
2. Put the settings in `/etc/attendance-backend.env` (`chmod 600`):
   - `DATABASE_URL`: a database account with only the rights the app needs, on a database that is not open to the internet.
   - `JWT_SECRET`: a long random value used nowhere else.
   - `CORS_ORIGINS`: the site's address, for example `https://attendance.example.org`.
   - `TRUSTED_PROXIES=1`: nginx is the one proxy in front. Use 2 if another proxy or a CDN sits in front of nginx, and 0 if the backend is reached directly. Too high lets a caller fake its address; too low makes every caller look like the proxy.
   - Leave `ENABLE_DOCS` unset (off).
3. Copy `attendance-backend.service` to `/etc/systemd/system/` and start it.
4. Keep the backend port closed to everything except nginx (the unit listens on 127.0.0.1 only).

The start command has `--no-server-header` (the Server header names uvicorn otherwise, finding ATT-04). nginx adds its own `Server: nginx`; `server_tokens off` in the nginx files hides its version.

With Docker the same applies: the `Dockerfile` already uses `--no-server-header` and `--no-proxy-headers`; run it behind nginx and set `TRUSTED_PROXIES`.
