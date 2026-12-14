"""Initialize an administrator in the current AegisOps database."""

import argparse
import getpass
import sys
import warnings

from sqlalchemy import select

from app.database import SessionLocal
from app.models.user import User
from app.schemas.auth import RegisterRequest
from app.services.auth_service import password_hash


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("--password-stdin", action="store_true")
    args = parser.parse_args()
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        if not sys.stdin.isatty():
            parser.exit(1, "Administrator setup requires an interactive terminal.\n")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("New administrator password: ")
            if password != getpass.getpass("Confirm password: "):
                parser.exit(1, "Passwords must match.\n")
    try:
        request = RegisterRequest(username=args.username.strip(), password=password)
    except ValueError:
        parser.exit(1, "Use a 3–50 character username and a 10–30 character password from at least two character groups.\n")

    with SessionLocal.begin() as db:
        existing = db.scalar(select(User).where(User.username == request.username))
        if existing is None:
            db.add(User(username=request.username, password_hash=password_hash.hash(password), role="admin"))
        elif existing.role != "admin" or not password_hash.verify(password, existing.password_hash):
            parser.exit(1, "An account with that name already exists.\n")
    print("Administrator ready.")


if __name__ == "__main__":
    main()
