"""Maintenance commands, for whoever runs the server:

python -m app.cli promote someone@example.com
python -m app.cli reset-password someone@example.com
python -m app.cli new-key
python -m app.cli rotate-keys
"""

import argparse
import getpass
import sys

from sqlalchemy import select

import app.data.models
import app.documents.models
import app.letters.models  # noqa: F401 - rotate-keys must know every table

from .accounts.models import User, UserRole
from .accounts.service import MIN_PASSWORD, AccountService
from .core.config import Settings, get_settings
from .core.crypto import FileCipher, TextCipher
from .core.database import Database
from .core.errors import AppError
from .core.keys import KeyProblem, MasterKeys, load_keys
from .jobs.rotation import KeyRotation
from .jobs.storage import FileStorage


def main() -> int:
    parser = argparse.ArgumentParser(prog="tidydoc")
    commands = parser.add_subparsers(dest="command", required=True)
    promote = commands.add_parser("promote", help="make an existing user an administrator")
    promote.add_argument("email")
    reset = commands.add_parser("reset-password", help="set a new password and sign the user out everywhere")
    reset.add_argument("email")
    commands.add_parser("new-key", help="create a master key and show how to install it")
    commands.add_parser("rotate-keys", help="move all files and encrypted texts to the newest master key")
    arguments = parser.parse_args()
    settings = get_settings()
    try:
        if arguments.command == "new-key":
            return _new_key(settings)
        if arguments.command == "rotate-keys":
            return _rotate_keys(settings)
    except KeyProblem as problem:
        return _complain(str(problem))
    with Database(settings.database_url).session() as db:
        user = db.scalar(select(User).where(User.email == arguments.email.strip().lower()))
        if user is None:
            return _complain("No account uses that email.")
        if arguments.command == "reset-password":
            # Typed, not passed as an argument: arguments end up in the shell history.
            password = getpass.getpass("New password: ")
            if len(password) < MIN_PASSWORD:
                return _complain(f"Passwords need at least {MIN_PASSWORD} characters.")
            try:
                AccountService(db).set_password(user, password)
            except AppError as error:
                return _complain(error.message)
            print(f"Password changed. {user.email} is signed out on every device.")
            return 0
        user.role = UserRole.ADMIN
        db.commit()
        print(f"{user.email} is now an administrator.")
    return 0


def _complain(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def _new_key(settings: Settings) -> int:
    existing = settings.master_keys.get_secret_value()
    version = max(MasterKeys.parse(existing).by_version) + 1 if existing else 1
    # Only the key goes to standard output, so it can be sent straight into a secrets manager.
    print(MasterKeys.generate(version))
    if existing:
        say = ("Put it FIRST in TIDYDOC_MASTER_KEYS, a comma, then the old value. Restart the server, run rotate-keys, "
               "and only then remove the old key.")  # fmt: skip
    else:
        say = ("Set it as TIDYDOC_MASTER_KEYS and keep a copy somewhere safe, away from the backups of the data. "
               "If it is lost, nobody can open the stored files again.")  # fmt: skip
    print(say, file=sys.stderr)
    return 0


def _rotate_keys(settings: Settings) -> int:
    keys = load_keys(settings)
    texts = TextCipher(keys)
    with Database(settings.database_url, texts).session() as db:
        moved = KeyRotation(db, FileStorage(settings.storage_dir, FileCipher(keys)), texts).run()
    print(f"Moved to key {keys.current}: {moved.files} files and {moved.values} database values.")
    if moved.failed:
        return _complain(
            f"{moved.failed} items could not be opened. Keep the old key until they have expired."
        )
    print("Older master keys can now be removed from TIDYDOC_MASTER_KEYS.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
