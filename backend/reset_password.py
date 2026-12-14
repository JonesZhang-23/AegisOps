"""Reset an AegisOps password from the local backend console."""

import argparse
import getpass
import sys
import warnings

from sqlalchemy import select

from app.database import SessionLocal
from app.models.user import User
from app.schemas.auth import validate_password
from app.services.auth_service import password_hash, replace_password


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.exit(1, "Password recovery requires an interactive terminal.\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        new_password = getpass.getpass("New password: ")
        confirmation = getpass.getpass("Confirm new password: ")
    if new_password != confirmation:
        parser.exit(1, "Passwords must match.\n")
    try:
        validate_password(new_password)
    except ValueError:
        parser.exit(1, "Use 10 to 30 characters from at least two groups: letters, digits, symbols.\n")

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.username == args.username))
        if user is None:
            parser.exit(1, "Account does not exist.\n")
        if password_hash.verify(new_password, user.password_hash):
            parser.exit(1, "Choose a password different from the current one.\n")
        if not replace_password(db, user, new_password):
            parser.exit(1, "Password changed concurrently. Retry recovery.\n")
    print("Password reset. Sign in with the new password.")


if __name__ == "__main__":
    main()
