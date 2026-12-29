"""SQLite storage. Issued documents and the audit log are append-only at the database level."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import DB_PATH
from .security import chain_hash

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('owner','staff')),
  issuer_code TEXT NOT NULL UNIQUE,
  code_index TEXT NOT NULL UNIQUE,
  code_hash TEXT NOT NULL,
  pin_hash TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  fails INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  last_login TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL,
  last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entry_tokens (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS assets (sha TEXT PRIMARY KEY, mime TEXT NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS counters (type TEXT PRIMARY KEY, next INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY,
  type TEXT NOT NULL CHECK (type IN ('invoice','receipt','credit_note')),
  number TEXT NOT NULL UNIQUE,
  iss_code TEXT NOT NULL UNIQUE,
  share_token TEXT NOT NULL UNIQUE,
  request_id TEXT NOT NULL UNIQUE,
  staff_id INTEGER NOT NULL REFERENCES users(id),
  staff_name TEXT NOT NULL,
  issuer_code TEXT NOT NULL,
  customer_name TEXT NOT NULL,
  customer_email TEXT NOT NULL DEFAULT '',
  customer_phone TEXT NOT NULL DEFAULT '',
  currency TEXT NOT NULL,
  subtotal INTEGER NOT NULL,
  tax INTEGER NOT NULL,
  total INTEGER NOT NULL,
  amount_paid INTEGER NOT NULL DEFAULT 0,
  issued_at TEXT NOT NULL,
  local_date TEXT NOT NULL,
  timezone TEXT NOT NULL,
  due_date TEXT,
  parent_id INTEGER REFERENCES documents(id),
  snapshot TEXT NOT NULL,
  pdf BLOB NOT NULL,
  pdf_sha TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'issued' CHECK (status IN ('issued','void')),
  void_reason TEXT,
  void_at TEXT,
  void_by TEXT
);
CREATE INDEX IF NOT EXISTS documents_staff ON documents(staff_id, id);
CREATE INDEX IF NOT EXISTS documents_parent ON documents(parent_id);
CREATE INDEX IF NOT EXISTS documents_date ON documents(local_date);
CREATE TRIGGER IF NOT EXISTS documents_locked BEFORE UPDATE OF
  id,type,number,iss_code,share_token,request_id,staff_id,staff_name,issuer_code,customer_name,
  customer_email,customer_phone,currency,subtotal,tax,total,amount_paid,issued_at,local_date,
  timezone,due_date,parent_id,snapshot,pdf,pdf_sha,prev_hash,hash
  ON documents BEGIN SELECT RAISE(ABORT, 'Issued documents are locked'); END;
CREATE TRIGGER IF NOT EXISTS documents_void_final BEFORE UPDATE ON documents WHEN OLD.status = 'void'
  BEGIN SELECT RAISE(ABORT, 'Voided documents are final'); END;
CREATE TRIGGER IF NOT EXISTS documents_keep BEFORE DELETE ON documents
  BEGIN SELECT RAISE(ABORT, 'Issued documents cannot be deleted'); END;
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  actor_code TEXT NOT NULL,
  action TEXT NOT NULL,
  doc_number TEXT,
  detail TEXT NOT NULL,
  ip TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_locked BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT, 'The audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_keep BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT, 'The audit log is append-only'); END;
CREATE TABLE IF NOT EXISTS devices (
  id INTEGER PRIMARY KEY,
  doc_id INTEGER NOT NULL REFERENCES documents(id),
  model TEXT NOT NULL,
  serial TEXT NOT NULL,
  imei TEXT NOT NULL,
  tier TEXT NOT NULL CHECK (tier IN ('new','used')),
  condition TEXT NOT NULL,
  battery INTEGER,
  purchase_date TEXT NOT NULL,
  warranty_until TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS devices_imei ON devices(imei);
CREATE INDEX IF NOT EXISTS devices_serial ON devices(serial);
CREATE INDEX IF NOT EXISTS devices_doc ON devices(doc_id);
CREATE TRIGGER IF NOT EXISTS devices_locked BEFORE UPDATE ON devices
  BEGIN SELECT RAISE(ABORT, 'Device records are locked'); END;
CREATE TRIGGER IF NOT EXISTS devices_keep BEFORE DELETE ON devices
  BEGIN SELECT RAISE(ABORT, 'Device records cannot be deleted'); END;
CREATE TABLE IF NOT EXISTS stock (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('device','item')),
  name TEXT NOT NULL,
  storage TEXT NOT NULL DEFAULT '',
  supplier TEXT NOT NULL,
  serial TEXT NOT NULL DEFAULT '',
  imei TEXT NOT NULL DEFAULT '',
  tier TEXT NOT NULL DEFAULT '',
  condition TEXT NOT NULL DEFAULT '',
  battery INTEGER,
  currency TEXT NOT NULL,
  price INTEGER NOT NULL,
  added_by TEXT NOT NULL,
  added_code TEXT NOT NULL,
  added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_moves (
  id INTEGER PRIMARY KEY,
  stock_id INTEGER NOT NULL REFERENCES stock(id),
  change INTEGER NOT NULL,
  reason TEXT NOT NULL,
  doc_id INTEGER REFERENCES documents(id),
  actor TEXT NOT NULL,
  actor_code TEXT NOT NULL,
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS stock_moves_stock ON stock_moves(stock_id);
CREATE INDEX IF NOT EXISTS stock_moves_doc ON stock_moves(doc_id);
CREATE TRIGGER IF NOT EXISTS stock_keep BEFORE DELETE ON stock
  BEGIN SELECT RAISE(ABORT, 'Stock records cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS stock_moves_locked BEFORE UPDATE ON stock_moves
  BEGIN SELECT RAISE(ABORT, 'Stock history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS stock_moves_keep BEFORE DELETE ON stock_moves
  BEGIN SELECT RAISE(ABORT, 'Stock history is append-only'); END;
CREATE TABLE IF NOT EXISTS push_subscriptions (
  endpoint TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  p256dh TEXT NOT NULL,
  auth TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY,
  doc_id INTEGER REFERENCES documents(id),
  event TEXT NOT NULL,
  body TEXT NOT NULL,
  created_at TEXT NOT NULL,
  read_at TEXT
);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  doc_id INTEGER REFERENCES documents(id),
  target TEXT NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  attempts INTEGER NOT NULL DEFAULT 0,
  next_at TEXT NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL,
  sent_at TEXT
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox(status, next_at);
"""

WARRANTY_TERMS = """Covered: Manufacturing defects and workmanship only.
Not covered: Any physical damage (drops, cracks, impact or a bent frame) or any liquid or water damage voids the warranty.
Opened or repaired elsewhere: The warranty is void immediately if the device is opened, altered or repaired by any unauthorized third party. Tamper-evident security seals must remain intact.
Proof of sale: The IMEI, serial number and condition recorded on the signed receipt are the definitive proof of the device sold. A device that does not match them will not be accepted under this warranty."""

DEFAULT_SETTINGS = {
    "business_name": "Sammie Tech and Mobile Hub", "phone": "08165979759",
    "address": "21 Arala Street, off Airport Road\nBenin City, Edo State", "email": "", "website": "", "tax_id": "", "cac_number": "BN 3529584",
    "accounts": [], "payment_other": "",
    "currency": "NGN", "tax_rate": "0", "tax_label": "VAT", "timezone": "Africa/Lagos",
    "terms": "Payment is due within 14 days of the invoice date.", "due_days": 14,
    "thank_you": "Thank you", "logo": "",
    "staff_can_void": False, "require_signature": True,
    "warranty_new_months": 1, "warranty_used_days": 14, "warranty_terms": WARRANTY_TERMS, "owner_email": "", "notify_email": True, "webhook_url": "",
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect():
    con = sqlite3.connect(DB_PATH, timeout=20, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA synchronous = FULL")
    return con


def init():
    con = connect()
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(SCHEMA)
    if "battery" not in [r["name"] for r in con.execute("PRAGMA table_info(devices)")]:  # databases from before this field
        con.execute("ALTER TABLE devices ADD COLUMN battery INTEGER")
    for kind in ("invoice", "receipt", "credit_note"):
        con.execute("INSERT OR IGNORE INTO counters VALUES (?, 1)", (kind,))
    con.execute("INSERT OR IGNORE INTO settings VALUES (1, ?)", (json.dumps(DEFAULT_SETTINGS),))
    con.close()


@contextmanager
def reading():
    con = connect()
    try:
        yield con
    finally:
        con.close()


@contextmanager
def writing():
    """One writer at a time: numbering and the hash chain depend on it."""
    con = connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def get_settings(con):
    saved = json.loads(con.execute("SELECT body FROM settings WHERE id = 1").fetchone()[0])
    old = [saved.pop(k, "") for k in ("bank_name", "account_number", "account_name")]  # one account, before there was a list
    if "accounts" not in saved and old[1]:
        saved["accounts"] = [{"bank": old[0], "number": old[1], "name": old[2] or saved.get("business_name", "")}]
    saved["accounts"] = [{"active": True, **a} for a in saved.get("accounts", [])]
    return {**DEFAULT_SETTINGS, **saved}


def audit(con, actor, action, detail=None, doc_number=None, ip=""):
    """actor is a user row/dict, or None for the system or an unidentified visitor."""
    last = con.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    entry = {
        "at": now(), "actor": actor["name"] if actor else "System",
        "actor_code": actor["issuer_code"] if actor else "", "action": action,
        "doc_number": doc_number, "detail": json.dumps(detail or {}, ensure_ascii=False, sort_keys=True), "ip": ip,
    }
    previous = last["hash"] if last else ""
    entry["prev_hash"], entry["hash"] = previous, chain_hash(previous, entry)
    con.execute(
        "INSERT INTO audit (at,actor,actor_code,action,doc_number,detail,ip,prev_hash,hash) "
        "VALUES (:at,:actor,:actor_code,:action,:doc_number,:detail,:ip,:prev_hash,:hash)", entry)
