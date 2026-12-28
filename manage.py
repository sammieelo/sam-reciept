"""Maintenance commands, run on the server itself.

  python manage.py reset-owner      new owner login code and passcode, if you are locked out
  python manage.py check            verify that no record was altered
  python manage.py backup FILE      safe copy of the live database
"""
import getpass
import sqlite3
import sys

from desk import config, db, documents, security


def reset_owner():
    passcode = getpass.getpass("New owner passcode (8 or more characters): ")
    if len(passcode) < 8:
        sys.exit("The passcode must be at least 8 characters.")
    code = security.new_login_code()
    with db.writing() as con:
        owner = con.execute("SELECT * FROM users WHERE role = 'owner'").fetchone()
        if not owner:
            sys.exit("Setup has not been done yet. Start the app and follow the setup link.")
        con.execute("UPDATE users SET code_index=?, code_hash=?, pin_hash=?, fails=0, locked_until=NULL WHERE id=?",
                    (security.code_index(code), security.hash_secret(security.normalise_code(code)),
                     security.hash_secret(passcode), owner["id"]))
        con.execute("DELETE FROM sessions WHERE user_id = ?", (owner["id"],))
        db.audit(con, None, "Owner access reset from the server")
    print(f"New owner login code: {code}")


def check():
    with db.reading() as con:
        con.execute("BEGIN")
        count, problems = documents.check_integrity(con)
    print("\n".join(problems) or f"{count} documents checked. All records are intact.")
    sys.exit(1 if problems else 0)


def backup(target):
    with db.reading() as con, sqlite3.connect(target) as out:
        con.backup(out)
    print(f"Saved to {target}. Also keep a copy of {config.DATA_DIR / 'secret.key'} somewhere separate and private.")


if __name__ == "__main__":
    args = sys.argv[1:]
    db.init()
    if args == ["reset-owner"]:
        reset_owner()
    elif args == ["check"]:
        check()
    elif len(args) == 2 and args[0] == "backup":
        backup(args[1])
    else:
        print(__doc__)
