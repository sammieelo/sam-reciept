"""Reads configuration from the environment, with an optional .env file next to run.py."""
import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.umask(0o077)  # records and keys are readable only by the account that runs the app


def _load_env_file():
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


_load_env_file()


def _flag(name, default="0"):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


DATA_DIR = Path(os.environ.get("DATA_DIR") or ROOT / "data")
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "desk.db"

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
BASE_URL = (os.environ.get("BASE_URL") or f"http://localhost:{PORT}").rstrip("/")
IS_HTTPS = BASE_URL.startswith("https://")
TRUST_PROXY = _flag("TRUST_PROXY")
# Hosts behind Cloudflare, such as Render, put the visitor's real address in CF-Connecting-IP.
CLIENT_IP_HEADER = os.environ.get("CLIENT_IP_HEADER", "").strip().lower()

SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT") or 587)
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip() or SMTP_USER
# "starttls" (port 587), "ssl" (port 465) or "none" (local testing only)
SMTP_SECURITY = (os.environ.get("SMTP_SECURITY") or ("ssl" if SMTP_PORT == 465 else "starttls")).lower()

SESSION_IDLE_HOURS = float(os.environ.get("SESSION_IDLE_HOURS") or 12)
SESSION_MAX_DAYS = float(os.environ.get("SESSION_MAX_DAYS") or 14)  # then sign in again, however active
ALLOW_LOCAL_WEBHOOK = _flag("ALLOW_LOCAL_WEBHOOK")  # for the automated tests


def _secret_key():
    env = os.environ.get("SECRET_KEY", "").strip()
    if env:
        if len(env) < 32:
            raise SystemExit("SECRET_KEY must be at least 32 characters long.")
        return env.encode()
    path = DATA_DIR / "secret.key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_hex(32))
    return path.read_text().strip().encode()


SECRET = _secret_key()
