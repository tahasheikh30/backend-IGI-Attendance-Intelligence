"""
Creates the first admin account directly against the database.

There's no hardcoded fallback login anymore (see auth.py) -- every user
lives in the `users` table, and the in-app "manage users" panel needs an
existing admin to create anyone else. Run this once, after the app has
started at least once (so init_db() has created the users table), to
create that first admin:

    DATABASE_URL=<your db url> python3 bootstrap_admin.py

It will prompt for username, display name, and password (typed, not
echoed). You can also pass them as flags for scripted/CI use:

    DATABASE_URL=<your db url> python3 bootstrap_admin.py \\
        --username hr-admin --name "HR Admin" --password 'a-strong-password'

Safe to re-run: if a user with that username already exists, it reports
that and exits without changing anything, rather than silently
overwriting an existing account's password.
"""

import sys
import getpass
import argparse
import datetime

from db import get_conn, init_db
import auth


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", help="Login username for the new admin")
    parser.add_argument("--name", help="Display name")
    parser.add_argument("--password", help="Password (omit to be prompted securely instead)")
    args = parser.parse_args()

    username = args.username or input("Username: ").strip()
    name = args.name or input("Display name: ").strip()
    password = args.password or getpass.getpass("Password: ")

    if not username or not name or not password:
        print("Username, name, and password are all required.", file=sys.stderr)
        sys.exit(1)
    if len(password) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        sys.exit(1)

    init_db()  # make sure the users table exists

    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM users WHERE username = %s", (username,)).fetchone()
        if existing:
            print(f"A user named {username!r} already exists (id={existing['id']}) -- nothing changed.")
            sys.exit(0)

        conn.execute(
            "INSERT INTO users (username, name, password_hash, role, active, created_at) "
            "VALUES (%s,%s,%s,'admin',TRUE,%s)",
            (username, name, auth.hash_password(password), datetime.datetime.now().isoformat(timespec="seconds")),
        )

    print(f"Created admin {username!r}. You can now log in and use the Users panel to add more accounts.")


if __name__ == "__main__":
    main()
