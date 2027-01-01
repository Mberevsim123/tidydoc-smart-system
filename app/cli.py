"""Maintenance commands, for whoever runs the server:

python -m app.cli promote someone@example.com
python -m app.cli reset-password someone@example.com
"""

import argparse
import getpass
import sys

from sqlalchemy import select

from .accounts.models import User, UserRole
from .accounts.service import MIN_PASSWORD, AccountService
from .core.config import get_settings
from .core.database import Database
from .core.errors import AppError


def main() -> int:
    parser = argparse.ArgumentParser(prog="tidydoc")
    commands = parser.add_subparsers(dest="command", required=True)
    promote = commands.add_parser("promote", help="make an existing user an administrator")
    promote.add_argument("email")
    reset = commands.add_parser("reset-password", help="set a new password and sign the user out everywhere")
    reset.add_argument("email")
    arguments = parser.parse_args()
    with Database(get_settings().database_url).session() as db:
        user = db.scalar(select(User).where(User.email == arguments.email.strip().lower()))
        if user is None:
            print("No account uses that email.", file=sys.stderr)
            return 1
        if arguments.command == "reset-password":
            # Typed, not passed as an argument: arguments end up in the shell history.
            password = getpass.getpass("New password: ")
            if len(password) < MIN_PASSWORD:
                print(f"Passwords need at least {MIN_PASSWORD} characters.", file=sys.stderr)
                return 1
            try:
                AccountService(db).set_password(user, password)
            except AppError as error:
                print(error.message, file=sys.stderr)
                return 1
            print(f"Password changed. {user.email} is signed out on every device.")
            return 0
        user.role = UserRole.ADMIN
        db.commit()
        print(f"{user.email} is now an administrator.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
