"""
Creates the first admin account directly against the database.

There is no hardcoded login: every user lives in the ``users`` table, and the in-app "manage users"
panel needs an existing admin to create anyone else. Run this once to create that first admin:

    DATABASE_URL=<your db url> python3 -m app.cli.bootstrap_admin

It prompts for username, display name and password (typed, not echoed). For scripted use:

    DATABASE_URL=<your db url> python3 -m app.cli.bootstrap_admin \\
        --username hr-admin --name "HR Admin" --password 'a-strong-password'

Safe to re-run: if the username already exists it says so and changes nothing, rather than
overwriting an existing account's password.
"""

import argparse
import getpass
import sys

from app.config import Settings
from app.container import Container
from app.domain.roles import Role
from app.services.users import MIN_PASSWORD_LENGTH


def main(argv: list[str] | None = None, container: Container | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--username", help="Login username for the new admin")
    parser.add_argument("--name", help="Display name")
    parser.add_argument("--password", help="Password (omit to be prompted securely instead)")
    args = parser.parse_args(argv)

    username = args.username or input("Username: ").strip()
    name = args.name or input("Display name: ").strip()
    password = args.password or getpass.getpass("Password: ")

    if not username or not name or not password:
        print("Username, name, and password are all required.", file=sys.stderr)
        sys.exit(1)
    if len(password) < MIN_PASSWORD_LENGTH:
        print(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.", file=sys.stderr)
        sys.exit(1)

    owns_container = container is None  # only close what this function created
    container = container or Container(Settings.from_env())
    try:
        container.database.init_schema()  # make sure the users table exists
        with container.uow_factory() as uow:
            existing = uow.users.get_by_username(username)
            if existing:
                print(f"A user named {username!r} already exists (id={existing['id']}) -- nothing changed.")
                sys.exit(0)
            uow.users.insert(
                username,
                name,
                container.hasher.hash(password),
                Role.ADMIN.value,
                container.clock.now().isoformat(timespec="seconds"),
            )
    finally:
        if owns_container:
            container.close()

    print(f"Created admin {username!r}. You can now log in and use the Users panel to add more accounts.")


if __name__ == "__main__":
    main()
