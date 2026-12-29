"""Maintenance commands, run on the server itself.

  python manage.py owner-login      new owner login code and passcode, and signs you in
  python manage.py check            verify that no record was altered
  python manage.py backup FILE      safe copy of the live database
"""
import os
import secrets
import sqlite3
import subprocess
import sys
import time
import webbrowser
from datetime import datetime, timedelta, timezone

from desk import config, db, documents, local, security


def ask_passcode():
    """Shown while typing, and asked twice, so a slip cannot lock the owner out."""
    print("\n  Choose a new owner passcode, 8 or more letters or numbers.\n  You will see what you type, so make sure nobody is watching.\n")
    while True:
        first = input("  New passcode:       ").strip()
        if len(first) < 8:
            print("  That is too short. It needs 8 or more.\n")
        elif security.too_simple(first):
            print("  That is too easy to guess. Mix words and numbers only you would know.\n")
        elif input("  Type it once more:  ").strip() != first:
            print("  Those two were not the same. Try again.\n")
        else:
            return first


def owner_login():
    with db.reading() as con:
        owner = con.execute("SELECT * FROM users WHERE role = 'owner'").fetchone()
    if not owner:
        sys.exit(f"\n  This copy has no owner yet, so it is not the one with your records.\n  It is in {config.ROOT}\n"
                 "  Look for another receipt-desk folder, and use owner-login in that one.\n")
    state = local.running()
    if state == "other":
        sys.exit(local.OTHER + "  3. Then double-click owner-login in the same folder.\n")
    passcode, code, token = ask_passcode(), security.new_login_code(), secrets.token_urlsafe(24)
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="milliseconds")
    with db.writing() as con:
        con.execute("UPDATE users SET code_index=?, code_hash=?, pin_hash=?, fails=0, locked_until=NULL WHERE id=?",
                    (security.code_index(code), security.hash_secret(security.normalise_code(code)),
                     security.hash_secret(passcode), owner["id"]))
        con.execute("DELETE FROM sessions WHERE user_id = ?", (owner["id"],))
        con.execute("DELETE FROM entry_tokens")
        con.execute("INSERT INTO entry_tokens VALUES (?,?,?)", (security.token_hash(token), owner["id"], expires))
        db.audit(con, None, "Owner access reset from the server")
    print(f"\n  Your new owner login code:  {code}\n  Write it down now, with the passcode you just chose. The old ones no longer work.\n")
    if config.IS_HTTPS:
        print(f"  Sign in at {config.BASE_URL}\n")
        return
    if state == "none":
        print("  Starting the receipt system...")
        extra = {"creationflags": subprocess.CREATE_NEW_CONSOLE} if os.name == "nt" else {"start_new_session": True}
        subprocess.Popen([sys.executable, str(config.ROOT / "run.py")], cwd=config.ROOT, **extra)
        for _ in range(60):
            if local.running() == "this":
                break
            time.sleep(0.5)
        else:
            sys.exit("  It did not start. Double-click start, then sign in with the new code.\n")
    link = f"http://localhost:{config.PORT}/#/enter/{token}"
    print("  Opening your browser, already signed in as the owner.\n")
    if not webbrowser.open(link):
        print(f"  If nothing opens, go to {link}\n")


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
    if args in (["owner-login"], ["reset-owner"]):
        owner_login()
    elif args == ["check"]:
        check()
    elif len(args) == 2 and args[0] == "backup":
        backup(args[1])
    else:
        print(__doc__)
