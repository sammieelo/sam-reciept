"""HTTP layer: sessions, roles, validation of settings and staff, and the routes themselves."""
import asyncio
import base64
import binascii
import contextlib
import csv
import hashlib
import io
import json
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, available_timezones

from PIL import Image
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import config, db, delivery, devices, documents, limits, push, security, stock
from .documents import Problem, clean, clean_email
from .money import CURRENCIES, decimal

log = logging.getLogger("desk")
STATIC = config.ROOT / "static"
COOKIE = "__Host-desk" if config.IS_HTTPS else "desk"
MAX_BODY, MAX_PUBLIC_BODY = 3 * 1024 * 1024, 32 * 1024
SETUP_FILE = config.DATA_DIR / "setup.key"
routes = []


MAX_PIN_FAILS, LOCK_MINUTES = 5, 15


class Context:
    __slots__ = ("user", "data", "query", "path", "ip", "token")


def client_ip(request):
    if config.TRUST_PROXY and config.CLIENT_IP_HEADER:
        given = request.headers.get(config.CLIENT_IP_HEADER, "").strip()[:64]
        if given:
            return limits.network(given)
    if config.TRUST_PROXY:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return limits.network(forwarded.split(",")[-1].strip()[:64])
    return limits.network(request.client.host) if request.client else ""


def session_user(token, active=True):
    """active=False looks without counting as activity, so an open tab alone cannot keep someone signed in."""
    if not token:
        return None
    hashed = security.token_hash(token)
    with db.reading() as con:
        row = con.execute("SELECT u.*, s.last_seen, s.created_at started FROM sessions s JOIN users u ON u.id = s.user_id "
                          "WHERE s.token_hash = ?", (hashed,)).fetchone()
        if not row or not row["active"]:
            return None
        now = datetime.now(timezone.utc)
        idle = now - datetime.fromisoformat(row["last_seen"])
        if idle > timedelta(hours=config.SESSION_IDLE_HOURS) or now - datetime.fromisoformat(row["started"]) > timedelta(days=config.SESSION_MAX_DAYS):
            con.execute("DELETE FROM sessions WHERE token_hash = ?", (hashed,))
            return None
        if active and idle > timedelta(minutes=2):
            con.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (db.now(), hashed))
        return dict(row)


async def read_json(request, most):
    size, chunks = 0, []
    try:
        async with asyncio.timeout(60):  # a body sent a drip at a time cannot hold a connection open
            async for chunk in request.stream():
                size += len(chunk)
                if size > most:
                    raise Problem("That is too large to upload.", 413)
                chunks.append(chunk)
    except TimeoutError:
        raise Problem("The upload took too long. Check your internet and try again.", 408)
    try:
        data = json.loads(b"".join(chunks) or b"{}")
    except (ValueError, RecursionError):
        raise Problem("The request could not be read.")
    if not isinstance(data, dict):
        raise Problem("The request could not be read.")
    return data


def slow_down(allowed):
    if not allowed:
        raise Problem("Too many requests in a short time. Wait a minute and try again.", 429)


def route(path, method="GET", role="staff", limit=None):
    """role: 'public', 'staff' (anyone signed in) or 'owner'. limit: an extra limit from limits.NAMED."""

    def wrap(fn):
        async def endpoint(request):
            ctx = Context()
            try:
                ctx.token = request.cookies.get(COOKIE)
                ctx.ip = client_ip(request)
                ctx.query, ctx.path, ctx.data = dict(request.query_params), request.path_params, {}
                if method != "GET":
                    # Cross-site pages cannot set this header or send this content type without being refused.
                    if (request.headers.get("x-desk") != "1"
                            or not request.headers.get("content-type", "").startswith("application/json")):
                        raise Problem("This request was blocked.", 403)
                ctx.user = await run_in_threadpool(session_user, ctx.token)
                slow_down(limits.signed_in.take(ctx.user["id"]) if ctx.user else limits.visitors.take(ctx.ip))
                if role != "public" and not ctx.user:
                    raise Problem("Sign in to continue.", 401)
                if role == "owner" and ctx.user["role"] != "owner":
                    raise Problem("Only the owner can do this.", 403)
                if ctx.user and method != "GET":
                    slow_down(limits.changes.take(ctx.user["id"]))
                if limit:
                    slow_down(limits.NAMED[limit].take(ctx.user["id"]))
                if method != "GET":  # read only once we know who is asking
                    ctx.data = await read_json(request, MAX_BODY if ctx.user else MAX_PUBLIC_BODY)
                result = await run_in_threadpool(fn, ctx)
                return result if isinstance(result, Response) else JSONResponse(result)
            except Problem as e:
                return JSONResponse({"error": str(e)}, e.status, {"Retry-After": "60"} if e.status == 429 else None)
            except Exception:
                log.exception("%s %s failed", method, path)
                return JSONResponse({"error": "Something went wrong on the server. Nothing was saved."}, 500)

        routes.append(Route(path, endpoint, methods=[method], name=fn.__name__))
        return fn

    return wrap


# ------------------------------------------------------------ setup and sign-in

def needs_setup(con):
    return not con.execute("SELECT 1 FROM users WHERE role = 'owner'").fetchone()


def setup_key():
    if not SETUP_FILE.exists():
        SETUP_FILE.write_text(secrets.token_urlsafe(12))
    return SETUP_FILE.read_text().strip()


def public_user(user):
    return {"id": user["id"], "name": user["name"], "role": user["role"], "issuer_code": user["issuer_code"]} if user else None


def start_session(con, user_id):
    token = secrets.token_urlsafe(32)
    edge = datetime.now(timezone.utc) - timedelta(hours=config.SESSION_IDLE_HOURS)
    oldest = datetime.now(timezone.utc) - timedelta(days=config.SESSION_MAX_DAYS)
    con.execute("DELETE FROM sessions WHERE last_seen < ? OR created_at < ?",
                (edge.isoformat(timespec="milliseconds"), oldest.isoformat(timespec="milliseconds")))
    con.execute("INSERT INTO sessions VALUES (?,?,?,?)", (security.token_hash(token), user_id, db.now(), db.now()))
    return token


def with_cookie(body, token):
    res = JSONResponse(body)
    res.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=config.IS_HTTPS, path="/")
    return res


def check_passcode(value):
    value = str(value or "")
    if not 8 <= len(value) <= 100:
        raise Problem("The owner passcode must be at least 8 characters.")
    if security.too_simple(value):
        raise Problem("That passcode is too easy to guess. Mix words and numbers only you would know.")
    return value


def check_pin(value):
    value = str(value or "").strip()
    if value and not re.fullmatch(r"\d{4,8}", value):
        raise Problem("A PIN is 4 to 8 digits.")
    if value and security.too_simple(value):
        raise Problem("That PIN is too easy to guess. Avoid ones like 1111 or 1234.")
    return value


@route("/api/session", role="public")
def session(ctx):
    with db.reading() as con:
        s = db.get_settings(con)
        out = {"setup_needed": needs_setup(con), "user": public_user(ctx.user),
               "timezone": s["timezone"],
               "business": {"name": s["business_name"], "logo": s["logo"]}}
        if out["setup_needed"]:
            out["defaults"] = {k: s[k] for k in ("business_name", "phone", "address")}
        return out


@route("/api/setup", "POST", "public")
def setup(ctx):
    if not limits.sign_in.take(ctx.ip):
        raise Problem("Too many attempts. Wait 15 minutes and try again.", 429)
    if not secrets.compare_digest(str(ctx.data.get("key", "")).encode(), setup_key().encode()):
        raise Problem("The setup key does not match the one shown where the server is running.", 403)
    limits.sign_in.give_back(ctx.ip)
    passcode = check_passcode(ctx.data.get("passcode"))
    name = clean(ctx.data.get("owner_name"), "Your name", 60, True)
    code = security.new_login_code()
    with db.writing() as con:
        if not needs_setup(con):
            raise Problem("Setup is already done.", 409)
        settings = validate_settings(con, {k: ctx.data.get(k) for k in
                                           ("business_name", "phone", "address", "currency", "timezone", "owner_email", "tax_rate")
                                           if ctx.data.get(k) is not None})
        con.execute("UPDATE settings SET body = ?", (json.dumps(settings),))
        user = add_user(con, name, "owner", "OWN-01", code, passcode)
        db.audit(con, user, "Setup completed", {"business": settings["business_name"]}, ip=ctx.ip)
        con.execute("UPDATE users SET last_login = ? WHERE id = ?", (db.now(), user["id"]))
        token = start_session(con, user["id"])
    SETUP_FILE.unlink(missing_ok=True)
    return with_cookie({"login_code": code}, token)


def add_user(con, name, role, issuer_code, code, pin):
    cur = con.execute(
        "INSERT INTO users (name, role, issuer_code, code_index, code_hash, pin_hash, created_at) VALUES (?,?,?,?,?,?,?)",
        (name, role, issuer_code, security.code_index(code), security.hash_secret(security.normalise_code(code)),
         security.hash_secret(pin) if pin else None, db.now()))
    return con.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()


@route("/api/login", "POST", "public")
def login(ctx):
    if not limits.sign_in.take(ctx.ip):  # counted before checking, and given back if it was right
        raise Problem("Too many attempts from this connection. Wait 15 minutes and try again.", 429)
    code, pin = security.normalise_code(ctx.data.get("code")), str(ctx.data.get("pin") or "")[:100]
    with db.reading() as con:
        user = con.execute("SELECT * FROM users WHERE code_index = ?", (security.code_index(code),)).fetchone()
    # The slow hashes run outside the write lock. An unknown code costs the same time as a known one.
    code_ok = security.check_secret(code, user["code_hash"] if user else security.DUMMY_HASH)
    pin_ok = security.check_secret(pin, user["pin_hash"] if user and user["pin_hash"] else security.DUMMY_HASH)
    if user and not user["pin_hash"]:
        pin_ok = True
    known = bool(user and code_ok and user["active"])
    token = None
    with db.writing() as con:
        if known:  # read again under the lock, so tries sent all at once cannot outrun the pause
            user = con.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
            known = bool(user["active"])
        locked = known and user["locked_until"] and user["locked_until"] > db.now()
        if known and pin_ok and not locked:
            con.execute("UPDATE users SET fails = 0, locked_until = NULL, last_login = ? WHERE id = ?", (db.now(), user["id"]))
            token = start_session(con, user["id"])
            db.audit(con, user, "Signed in", ip=ctx.ip)
        else:
            if known and not locked:
                fails = con.execute("SELECT fails FROM users WHERE id = ?", (user["id"],)).fetchone()[0] + 1
                until = None
                if fails >= MAX_PIN_FAILS:
                    until = (datetime.now(timezone.utc) + timedelta(minutes=LOCK_MINUTES)).isoformat(timespec="milliseconds")
                    fails = 0
                con.execute("UPDATE users SET fails = ?, locked_until = ? WHERE id = ?", (fails, until, user["id"]))
                locked = bool(until)
            db.audit(con, user if known else None, "Sign-in failed", {"locked": bool(locked)}, ip=ctx.ip)
    if not token:
        if known and locked:
            raise Problem(f"Sign-in for this account is paused after several wrong tries. Wait {LOCK_MINUTES} minutes, then try again.", 401)
        raise Problem("That code and PIN do not match an active account. After several wrong tries, "
                      f"sign-in pauses for {LOCK_MINUTES} minutes.", 401)
    limits.sign_in.give_back(ctx.ip)
    return with_cookie({"user": public_user(user)}, token)


@route("/api/enter", "POST", "public")
def enter(ctx):
    """Signs the owner in from the one-time link that owner-login makes on the computer itself."""
    if not limits.sign_in.take(ctx.ip):
        raise Problem("Too many attempts from this connection. Wait 15 minutes and try again.", 429)
    hashed = security.token_hash(str(ctx.data.get("token") or ""))
    with db.writing() as con:
        user = con.execute("SELECT u.* FROM entry_tokens t JOIN users u ON u.id = t.user_id WHERE t.token_hash = ? AND t.expires_at > ? "
                           "AND u.active", (hashed, db.now())).fetchone()
        con.execute("DELETE FROM entry_tokens WHERE token_hash = ? OR expires_at <= ?", (hashed, db.now()))
        if user:
            token = start_session(con, user["id"])
            db.audit(con, user, "Signed in", {"with": "owner-login on the computer"}, ip=ctx.ip)
    if not user:
        raise Problem("This sign-in link has been used or has expired. Double-click owner-login again.", 401)
    limits.sign_in.give_back(ctx.ip)
    return with_cookie({"user": public_user(user)}, token)


@route("/api/logout", "POST")
def logout(ctx):
    with db.writing() as con:
        con.execute("DELETE FROM sessions WHERE token_hash = ?", (security.token_hash(ctx.token),))
        db.audit(con, ctx.user, "Signed out", ip=ctx.ip)
    res = JSONResponse({})
    res.delete_cookie(COOKIE, path="/", secure=config.IS_HTTPS, httponly=True, samesite="strict")
    return res


# ------------------------------------------------------------ documents

@route("/api/form")
def form(ctx):
    with db.reading() as con:
        s = db.get_settings(con)
        mine = "" if ctx.user["role"] == "owner" else f"WHERE staff_id = {int(ctx.user['id'])}"
        people = con.execute(f"SELECT snapshot FROM documents WHERE id IN (SELECT MAX(id) FROM documents {mine} "
                             "GROUP BY lower(customer_name)) ORDER BY id DESC LIMIT 300").fetchall()
        today = documents.today(con)
        symbol, places = CURRENCIES[s["currency"]]
        s["accounts"] = [a for a in s["accounts"] if a["active"]]
        return {**{k: s[k] for k in ("currency", "tax_rate", "tax_label", "business_name", "address", "logo",
                                     "accounts", "require_signature",
                                     "warranty_new_months", "warranty_used_days")}, "warranty": devices.terms(s), "stock": stock.available(con, s["currency"]),
                "symbol": symbol, "places": places, "methods": documents.METHODS, "today": today.isoformat(),
                "due": (today + timedelta(days=s["due_days"])).isoformat(), "email_ready": delivery.email_ready(),
                "customers": [json.loads(p["snapshot"])["customer"] for p in people]}


@route("/api/documents")
def list_documents(ctx):
    with db.reading() as con:
        return documents.search(con, ctx.user, ctx.query)


@route("/api/documents", "POST", limit="pdf")
def issue_document(ctx):
    with db.writing() as con:
        doc = documents.issue(con, ctx.data, ctx.user, ctx.ip)
        out = documents.detail(con, doc, ctx.user)
    delivery.nudge()
    return out


@route("/api/documents/preview", "POST", limit="pdf")
def preview_document(ctx):
    with db.reading() as con:
        return Response(documents.preview(con, ctx.data, ctx.user), media_type="application/pdf")


@route("/api/documents/{id:int}")
def one_document(ctx):
    with db.reading() as con:
        return documents.detail(con, documents.fetch(con, ctx.path["id"], ctx.user), ctx.user)


def pdf_response(con, doc, download=False):
    kind = "attachment" if download else "inline"
    return Response(documents.pdf_bytes(con, doc), media_type="application/pdf", headers={
        "Content-Disposition": f'{kind}; filename="{doc["number"]}.pdf"', "Cache-Control": "private, no-store"})


@route("/api/documents/{id:int}/pdf")
def document_pdf(ctx):
    with db.reading() as con:
        return pdf_response(con, documents.fetch(con, ctx.path["id"], ctx.user), "download" in ctx.query)


@route("/api/documents/{id:int}/void", "POST")
def void_document(ctx):
    with db.writing() as con:
        out = documents.detail(con, documents.void(con, ctx.path["id"], ctx.data, ctx.user, ctx.ip), ctx.user)
    delivery.nudge()
    return out


@route("/api/documents/{id:int}/credit", "POST", "owner")
def credit_document(ctx):
    with db.writing() as con:
        out = documents.detail(con, documents.credit(con, ctx.path["id"], ctx.data, ctx.user, ctx.ip), ctx.user)
    delivery.nudge()
    return out


@route("/api/documents/{id:int}/email", "POST", limit="email")
def email_document(ctx):
    if not delivery.email_ready():
        raise Problem("Email is not set up on the server yet. Use the share link for now.")
    with db.writing() as con:
        doc = documents.fetch(con, ctx.path["id"], ctx.user)
        documents.email_customer(con, doc, ctx.user, ctx.ip, ctx.data.get("to"))
        out = documents.detail(con, doc, ctx.user)
    delivery.nudge()
    return out


def csv_safe(value):
    """Stops spreadsheet apps from running a cell that starts like a formula."""
    text = str(value if value is not None else "")
    return "'" + text if text[:1] in "=+-@\t\r" else text


@route("/api/devices")
def find_devices(ctx):
    with db.reading() as con:
        return {"rows": devices.find(con, ctx.query.get("q"), documents.today(con), ctx.user, documents._day)}


@route("/api/stock")
def list_stock(ctx):
    with db.reading() as con:
        return stock.listing(con, ctx.query, ctx.user)


@route("/api/stock", "POST")
def register_stock(ctx):
    with db.writing() as con:
        return {"id": stock.add(con, ctx.data, ctx.user, ctx.ip, documents.today(con), clean, Problem, documents._day)}


@route("/api/stock/{id:int}")
def stock_history(ctx):
    with db.reading() as con:
        return stock.history(con, ctx.path["id"], ctx.user, Problem)


@route("/api/stock/{id:int}/add", "POST")
def restock(ctx):
    with db.writing() as con:
        stock.add_more(con, ctx.path["id"], ctx.data, ctx.user, ctx.ip, Problem)
    return {}


@route("/api/stock/{id:int}/remove", "POST", "owner")
def remove_stock(ctx):
    with db.writing() as con:
        stock.remove(con, ctx.path["id"], ctx.data, ctx.user, ctx.ip, clean, Problem)
    return {}


@route("/api/stock/{id:int}/price", "POST", "owner")
def price_stock(ctx):
    with db.writing() as con:
        stock.set_price(con, ctx.path["id"], ctx.data, ctx.user, ctx.ip, Problem)
    return {}


@route("/api/push", role="owner")
def push_key(ctx):
    with db.reading() as con:
        return {"key": push.public_key(), "count": con.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0]}


@route("/api/push", "POST", "owner")
def push_subscribe(ctx):
    try:
        sub = push.check_subscription(ctx.data)
    except (ValueError, TypeError):
        raise Problem("This browser's push service is not supported. Try Chrome, Edge, Firefox or Safari.")
    with db.writing() as con:
        con.execute("INSERT OR REPLACE INTO push_subscriptions VALUES (?,?,?,?,?)",
                    (sub["endpoint"], ctx.user["id"], sub["p256dh"], sub["auth"], db.now()))
        db.audit(con, ctx.user, "Push alerts turned on for a device", ip=ctx.ip)
    return {}


@route("/api/push/remove", "POST", "owner")
def push_unsubscribe(ctx):
    with db.writing() as con:
        con.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (str(ctx.data.get("endpoint")),))
        db.audit(con, ctx.user, "Push alerts turned off for a device", ip=ctx.ip)
    return {}


@route("/api/export.csv", role="owner", limit="heavy")
def export(ctx):
    from .money import plain
    with db.reading() as con:
        rows = documents.search(con, ctx.user, ctx.query, everything=True)["rows"]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Number", "Type", "Status", "Issued at (UTC)", "Local date", "Timezone", "Verification code", "Staff",
                "Issuer code", "Customer", "Customer email", "Customer phone", "Currency", "Subtotal", "Tax", "Total",
                "Amount received", "Devices", "Due date", "Void reason", "Voided by", "Voided at"])
    for d in rows:
        c = d["currency"]
        w.writerow([csv_safe(v) for v in (
            d["number"], documents.NOUN[d["type"]], d["status"], d["issued_at"], d["local_date"], d["timezone"],
            d["iss_code"], d["staff_name"], d["issuer_code"], d["customer_name"], d["customer_email"],
            d["customer_phone"], c, plain(d["subtotal"], c), plain(d["tax"], c), plain(d["total"], c),
            plain(d["amount_paid"], c) if d["type"] == "receipt" else "", devices.summary(json.loads(d["snapshot"])), d["due_date"], d["void_reason"], d["void_by"], d["void_at"])])
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="register-{datetime.now():%Y-%m-%d}.csv"', "Cache-Control": "no-store"})


# ------------------------------------------------------------ owner: overview, audit, alerts

@route("/api/overview", role="owner")
def overview(ctx):
    with db.reading() as con:
        return documents.overview(con)


@route("/api/audit", role="owner")
def audit_log(ctx):
    q = str(ctx.query.get("q", ""))[:100]
    like = "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"
    page = min(int(ctx.query["page"]), 10 ** 6) if str(ctx.query.get("page", "")).isdigit() else 1
    page = max(page, 1)
    where = " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in ("actor", "actor_code", "action", "doc_number", "detail"))
    with db.reading() as con:
        tz = documents.tz_of(db.get_settings(con))
        count = con.execute(f"SELECT COUNT(*) FROM audit WHERE {where}", [like] * 5).fetchone()[0]
        rows = con.execute(f"SELECT id, at, actor, actor_code, action, doc_number, detail, ip FROM audit WHERE {where} "
                           "ORDER BY id DESC LIMIT 60 OFFSET ?", [like] * 5 + [(page - 1) * 60]).fetchall()
    out = []
    for r in rows:
        detail = json.loads(r["detail"])
        detail.pop("record", None)
        local = datetime.fromisoformat(r["at"]).astimezone(tz)
        out.append({**dict(r), "detail": detail, "time": f"{local.day} {local:%b %Y, %H:%M:%S}"})
    return {"rows": out, "count": count, "page": page, "pages": max(1, -(-count // 60))}


@route("/api/integrity", "POST", "owner", "heavy")
def integrity(ctx):
    with db.reading() as con:
        con.execute("BEGIN")
        count, problems = documents.check_integrity(con)
    return {"documents": count, "problems": problems[:50]}


@route("/api/notifications", role="owner")
def notifications(ctx):
    with db.reading() as con:
        rows = con.execute("SELECT id, doc_id, event, body, created_at, read_at FROM notifications ORDER BY id DESC LIMIT 40").fetchall()
        unread = con.execute("SELECT COUNT(*) FROM notifications WHERE read_at IS NULL").fetchone()[0]
        failed = con.execute("SELECT COUNT(*) FROM outbox WHERE kind <> 'customer_email' AND error IS NOT NULL AND status <> 'sent' "
                             "AND created_at > ?", ((datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),)).fetchone()[0]
    return {"unread": unread, "undelivered": failed, "items": [{**dict(r), "body": json.loads(r["body"])} for r in rows]}


@route("/api/notifications/read", "POST", "owner")
def read_notifications(ctx):
    with db.writing() as con:
        con.execute("UPDATE notifications SET read_at = ? WHERE read_at IS NULL AND id <= ?",
                    (db.now(), int(ctx.data.get("up_to") or 0)))
    return {}


async def events(request):
    """Server-sent events: tells an open owner screen the moment something is issued."""
    token = request.cookies.get(COOKIE)
    user = await run_in_threadpool(session_user, token)
    if not user or user["role"] != "owner":
        return JSONResponse({"error": "Only the owner can do this."}, 403)
    if len(delivery.hub.queues) >= 20:
        return JSONResponse({"error": "Too many open screens. Close some and try again."}, 429)

    async def stream():
        q = delivery.hub.subscribe()
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    await asyncio.wait_for(q.get(), 20)
                    yield "event: alert\ndata: new\n\n"
                except asyncio.TimeoutError:
                    if not await run_in_threadpool(session_user, token, False):
                        return
                    yield ": still here\n\n"
        finally:
            delivery.hub.queues.discard(q)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------ owner: staff

def staff_row(con, user_id):
    row = con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise Problem("Staff account not found.", 404)
    return row


@route("/api/staff", role="owner")
def list_staff(ctx):
    with db.reading() as con:
        rows = con.execute(
            "SELECT u.id, u.name, u.role, u.issuer_code, u.active, u.last_login, u.pin_hash IS NOT NULL has_pin, "
            "(SELECT COUNT(*) FROM documents d WHERE d.staff_id = u.id) documents FROM users u "
            "ORDER BY u.role, u.active DESC, u.issuer_code").fetchall()
        used = [int(m[1]) for r in rows if (m := re.fullmatch(r"ST-(\d+)", r["issuer_code"]))]
    return {"staff": [dict(r) for r in rows], "next_code": f"ST-{max(used, default=0) + 1:02d}"}


@route("/api/staff", "POST", "owner")
def create_staff(ctx):
    name = clean(ctx.data.get("name"), "Name", 60, True)
    issuer = clean(ctx.data.get("issuer_code"), "Issuer code", 10, True).upper()
    if not re.fullmatch(r"[A-Z]{2,4}-\d{2,4}", issuer):
        raise Problem("An issuer code is 2 to 4 letters, a hyphen and 2 to 4 digits, such as ST-01.")
    pin, code = check_pin(ctx.data.get("pin")), security.new_login_code()
    with db.writing() as con:
        if con.execute("SELECT 1 FROM users WHERE issuer_code = ?", (issuer,)).fetchone():
            raise Problem(f"{issuer} is already taken. Issuer codes are never reused, even for former staff.")
        user = add_user(con, name, "staff", issuer, code, pin)
        db.audit(con, ctx.user, "Staff account created", {"staff": name, "issuer_code": issuer, "pin": bool(pin)}, ip=ctx.ip)
    return {"id": user["id"], "login_code": code, "name": name}


def need_owner_passcode(ctx):
    if not limits.owner_passcode.take(ctx.user["id"]):
        raise Problem("Too many wrong tries. Wait 15 minutes, then try again.", 429)
    if not security.check_secret(str(ctx.data.get("current") or "")[:100], ctx.user["pin_hash"]):
        raise Problem("The current passcode is not right.", 403)
    limits.owner_passcode.give_back(ctx.user["id"])


@route("/api/staff/{id:int}", "POST", "owner")
def update_staff(ctx):
    with db.reading() as con:
        user = staff_row(con, ctx.path["id"])
    if "name" in ctx.data:  # documents keep the name they were issued under
        name = clean(ctx.data["name"], "Name", 60, True)
        if name != user["name"]:
            with db.writing() as con:
                con.execute("UPDATE users SET name = ? WHERE id = ?", (name, user["id"]))
                db.audit(con, ctx.user, "Name changed", {"from": user["name"], "to": name, "issuer_code": user["issuer_code"]}, ip=ctx.ip)
        return {"name": name}
    if user["role"] == "owner":
        need_owner_passcode(ctx)
        hashed = security.hash_secret(check_passcode(ctx.data.get("pin")))
        with db.writing() as con:
            con.execute("UPDATE users SET pin_hash = ? WHERE id = ?", (hashed, user["id"]))
            con.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash <> ?", (user["id"], security.token_hash(ctx.token)))
            db.audit(con, ctx.user, "Owner passcode changed", ip=ctx.ip)
        return {}
    with db.writing() as con:
        if "active" in ctx.data:
            active = bool(ctx.data["active"])
            con.execute("UPDATE users SET active = ?, fails = 0, locked_until = NULL WHERE id = ?", (active, user["id"]))
            if not active:
                con.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
            db.audit(con, ctx.user, "Staff account reactivated" if active else "Staff account deactivated",
                     {"staff": user["name"], "issuer_code": user["issuer_code"]}, ip=ctx.ip)
        if "pin" in ctx.data:
            pin = check_pin(ctx.data["pin"])
            con.execute("UPDATE users SET pin_hash = ?, fails = 0, locked_until = NULL WHERE id = ?",
                        (security.hash_secret(pin) if pin else None, user["id"]))
            con.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
            db.audit(con, ctx.user, "Staff PIN changed" if pin else "Staff PIN removed",
                     {"staff": user["name"], "issuer_code": user["issuer_code"]}, ip=ctx.ip)
    return {}


@route("/api/staff/{id:int}/code", "POST", "owner")
def new_code(ctx):
    with db.reading() as con:
        user = staff_row(con, ctx.path["id"])
    if user["role"] == "owner":
        need_owner_passcode(ctx)
    code = security.new_login_code()
    hashed = security.hash_secret(security.normalise_code(code))
    with db.writing() as con:
        con.execute("UPDATE users SET code_index = ?, code_hash = ?, fails = 0, locked_until = NULL WHERE id = ?",
                    (security.code_index(code), hashed, user["id"]))
        con.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash <> ?", (user["id"], security.token_hash(ctx.token)))
        db.audit(con, ctx.user, "Login code replaced", {"staff": user["name"], "issuer_code": user["issuer_code"]}, ip=ctx.ip)
    return {"login_code": code, "name": user["name"]}


# ------------------------------------------------------------ owner: settings

TEXT_LIMITS = {"business_name": 80, "phone": 40, "website": 80, "tax_id": 40, "cac_number": 30, "tax_label": 12, "thank_you": 40}
MULTILINE = {"address": 250, "payment_other": 250, "terms": 300, "warranty_terms": 1200}


def validate_settings(con, data):
    s = db.get_settings(con)
    for key, limit in TEXT_LIMITS.items():
        if key in data:
            s[key] = clean(data[key], key.replace("_", " ").capitalize().replace("Cac", "CAC"), limit, key in ("business_name", "tax_label"))
    for key, limit in MULTILINE.items():
        if key in data:
            s[key] = clean(data[key], key.replace("_", " ").capitalize(), limit, multiline=True)
    for key, label in (("email", "Business email"), ("owner_email", "Owner email")):
        if key in data:
            s[key] = clean_email(data[key], label)
    if "currency" in data:
        if data["currency"] not in CURRENCIES:
            raise Problem("Choose a currency from the list.")
        s["currency"] = data["currency"]
    if "tax_rate" in data:
        try:
            rate = decimal(data["tax_rate"] or 0, "Tax rate")
        except ValueError as e:
            raise Problem(str(e))
        if not 0 <= rate <= 100 or rate != round(rate, 3):
            raise Problem("Tax rate must be between 0 and 100, with up to 3 decimal places.")
        s["tax_rate"] = f"{rate.normalize():f}" if rate else "0"
    if "timezone" in data:
        if data["timezone"] not in available_timezones():
            raise Problem("Choose a timezone from the list.")
        s["timezone"] = data["timezone"]
    if "due_days" in data:
        if not re.fullmatch(r"\d{1,3}", str(data["due_days"])):
            raise Problem("Days until due must be a whole number up to 999.")
        s["due_days"] = int(data["due_days"])
    for key, label, top in (("warranty_new_months", "Warranty for brand-new devices", 60), ("warranty_used_days", "Warranty for used devices", 730)):
        if key in data:
            if not re.fullmatch(r"\d{1,3}", str(data[key])) or not 1 <= int(data[key]) <= top:
                raise Problem(f"{label} must be a whole number from 1 to {top}.")
            s[key] = int(data[key])
    if "warranty_terms" in data and not s["warranty_terms"]:
        raise Problem("The warranty terms cannot be empty, because they print on every document.")
    for key in ("staff_can_void", "notify_email", "require_signature"):
        if key in data:
            s[key] = bool(data[key])
    if "webhook_url" in data:
        url = str(data["webhook_url"] or "").strip()
        if url:
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname or len(url) > 500 or not url.isascii() or re.search(r"\s", url):
                raise Problem("The webhook address must start with https://")
            if not delivery.may_call(parts.hostname, resolve=False):
                raise Problem("The webhook address must be a public website, not a private network.")
        s["webhook_url"] = url
    if "logo" in data:
        logo = str(data["logo"] or "")
        if logo and not con.execute("SELECT 1 FROM assets WHERE sha = ?", (logo,)).fetchone():
            raise Problem("Upload the logo again.")
        s["logo"] = logo
    if not s["business_name"]:
        raise Problem("Business name is required.")
    return s


@route("/api/accounts", role="owner")
def list_accounts(ctx):
    with db.reading() as con:
        return {"accounts": db.get_settings(con)["accounts"]}


def save_accounts(con, settings, ctx, action, account):
    con.execute("UPDATE settings SET body = ?", (json.dumps(settings),))
    db.audit(con, ctx.user, action, {"account": documents.account_line(account)}, ip=ctx.ip)


@route("/api/accounts", "POST", "owner")
def add_account(ctx):
    with db.writing() as con:
        s = db.get_settings(con)
        account = documents.parse_account(ctx.data, s["currency"])
        if not account:
            raise Problem("Enter the bank name, account number and name of account.")
        if any(a["number"] == account["number"] for a in s["accounts"]):
            raise Problem(f"Account {account['number']} is already on the list.")
        if len(s["accounts"]) >= 20:
            raise Problem("You can keep up to 20 accounts. Remove one first.")
        s["accounts"].append({**account, "active": True})
        save_accounts(con, s, ctx, "Bank account added and switched on", account)
    return {}


@route("/api/accounts/{number}", "POST", "owner")
def change_account(ctx):
    with db.writing() as con:
        s = db.get_settings(con)
        account = next((a for a in s["accounts"] if a["number"] == ctx.path["number"]), None)
        if not account:
            raise Problem("That account is not on the list any more.", 404)
        if ctx.data.get("remove"):
            s["accounts"].remove(account)
            action = "Bank account removed"
        else:
            account["active"] = bool(ctx.data.get("active"))
            action = "Bank account switched on" if account["active"] else "Bank account switched off"
        save_accounts(con, s, ctx, action, account)
    return {}


@route("/api/settings", role="owner")
def read_settings(ctx):
    with db.reading() as con:
        counters = {r["type"]: r["next"] for r in con.execute("SELECT * FROM counters")}
        return {"settings": db.get_settings(con), "currencies": list(CURRENCIES), "timezones": sorted(available_timezones()),
                "counters": counters, "email": {"ready": delivery.email_ready(), "from": config.SMTP_FROM, "host": config.SMTP_HOST},
                "base_url": config.BASE_URL, "public": config.IS_HTTPS, "has_logo": bool(db.get_settings(con)["logo"]), "webhook_key": security.webhook_key()}


@route("/api/settings", "POST", "owner")
def save_settings(ctx):
    with db.writing() as con:
        before = db.get_settings(con)
        after = validate_settings(con, ctx.data)
        changed = {k: {"from": before[k], "to": after[k]} for k in after if after[k] != before[k]}
        for k in ("logo", "webhook_url"):
            if k in changed:
                changed[k] = "changed"
        con.execute("UPDATE settings SET body = ?", (json.dumps(after),))
        for kind, value in (ctx.data.get("counters") or {}).items():
            if kind not in documents.PREFIX or not re.fullmatch(r"\d{1,6}", str(value)):
                raise Problem("The next number must be a whole number up to 999999.")
            current = con.execute("SELECT next FROM counters WHERE type = ?", (kind,)).fetchone()[0]
            if int(value) < current:
                raise Problem(f"The next {documents.NOUN[kind].lower()} number can only go up. It is {current} now.")
            if int(value) > current:
                con.execute("UPDATE counters SET next = ? WHERE type = ?", (int(value), kind))
                changed[f"next_{kind}_number"] = {"from": current, "to": int(value)}
        if changed:
            db.audit(con, ctx.user, "Settings changed", changed, ip=ctx.ip)
    return {"changed": len(changed)}


@route("/api/settings/preview", "POST", "owner", "pdf")
def preview_settings(ctx):
    """A sample document drawn with settings that have not been saved yet."""
    with db.reading() as con:
        s = validate_settings(con, ctx.data)
        kind = "receipt" if ctx.data.get("kind") == "receipt" else "invoice"
        unit = 10 ** CURRENCIES[s["currency"]][1]
        items = [{"description": d, "qty": str(q), "price": p * unit, "total": p * q * unit}
                 for d, q, p in (("iPhone 11", 1, 150000), ("USB-C charger", 1, 8500), ("Screen protector", 2, 1500))]
        now = datetime.now(ZoneInfo(s["timezone"])).date()
        items[0]["device"] = devices.dated({"model": "iPhone 11", "serial": "SAMPLE1234", "imei": "490154203237518", "tier": "used",
                                            "condition": "Light scratches on the frame, screen clean", "battery": 84}, now, s, documents._day)
        if kind == "invoice":
            del items[0]["device"]
            items[0]["phone"] = {"model": "iPhone 11", "tier": "used"}
        subtotal = sum(i["total"] for i in items)
        tax = documents.whole(Decimal(subtotal) * Decimal(s["tax_rate"]) / 100)
        local = datetime.now(ZoneInfo(s["timezone"]))
        due = local.date() + timedelta(days=s["due_days"])
        snap = documents._snapshot(
            s, kind, local, ctx.user, {"name": "Sample customer", "address": "", "phone": "0800 000 0000", "email": ""},
            items, s["currency"], subtotal=subtotal, tax_rate=s["tax_rate"], tax_label=s["tax_label"], tax=tax,
            total=subtotal + tax, amount_paid=subtotal + tax if kind == "receipt" else 0, previously_paid=0, credited=0, balance=0,
            account=s["accounts"][0] if s["accounts"] else {"bank": "Your bank", "number": "0000000000", "name": s["business_name"]},
            method="Bank transfer", reference="", note="", due_date=None,
            due_label=documents._day(due) if kind == "invoice" else "", parent_number="", reason="")
        return Response(documents.render_preview(con, snap), media_type="application/pdf")


@route("/api/settings/logo", "POST", "owner", "upload")
def upload_logo(ctx):
    try:
        raw = base64.b64decode(str(ctx.data.get("data", "")), validate=True)
        img = Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "WEBP"))
        if img.width * img.height > 25_000_000:
            raise Problem("That image is too large. Use one under 5000 by 5000 pixels.")
        img = img.convert("RGBA")
        img.thumbnail((800, 800))
    except (binascii.Error, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise Problem("That file could not be read. Use a PNG, JPG or WebP image.")
    out = io.BytesIO()
    img.save(out, "PNG")  # re-encoding drops anything hidden in the original file
    sha = hashlib.sha256(out.getvalue()).hexdigest()
    with db.writing() as con:
        con.execute("INSERT OR IGNORE INTO assets VALUES (?, 'image/png', ?)", (sha, out.getvalue()))
    return {"logo": sha}


@route("/api/settings/test-email", "POST", "owner", "test_email")
def test_email(ctx):
    if not delivery.email_ready():
        raise Problem("Email is not set up yet. Add the SMTP details to the .env file and restart.")
    to = clean_email(ctx.data.get("to"), "Owner email", True)
    with db.reading() as con:
        name = db.get_settings(con)["business_name"]
    try:
        delivery.send_test(to, name)
    except Exception as e:
        raise Problem(f"The mail server refused: {str(e)[:200]}", 502)
    return {}


# ------------------------------------------------------------ public pages

@route("/logo/{sha}", role="public")
def logo(ctx):
    with db.reading() as con:  # only the current logo: signatures are stored in the same table
        row = con.execute("SELECT * FROM assets WHERE sha = ?", (ctx.path["sha"],)).fetchone()
        current = db.get_settings(con)["logo"]
    if not row or row["sha"] != current:
        raise Problem("Not found.", 404)
    return Response(row["data"], media_type=row["mime"], headers={"Cache-Control": "public, max-age=31536000, immutable"})


@route("/api/verify/{code}", role="public")
def verify(ctx):
    if not limits.code_checks.take(ctx.ip):
        raise Problem("Too many checks from this connection. Wait 10 minutes and try again.", 429)
    with db.reading() as con:
        found = documents.public_view(con, ctx.path["code"])
        name = db.get_settings(con)["business_name"]
    return {"found": found, "business": name}


@route("/d/{token}/{name}", role="public")
def shared_pdf(ctx):
    with db.reading() as con:
        doc = con.execute("SELECT * FROM documents WHERE share_token = ?", (ctx.path["token"],)).fetchone()
        if not doc:
            raise Problem("This link is not valid.", 404)
        return pdf_response(con, doc)


@route("/healthz", role="public")
def health(ctx):
    with db.reading() as con:
        con.execute("SELECT 1 FROM settings").fetchone()
    return {"ok": True, "copy": security.instance_id()}


async def index(request):
    return FileResponse(STATIC / "index.html")


async def verify_page(request):
    return FileResponse(STATIC / "verify.html")


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        # No real address here has these. On Windows a colon can reach hidden file streams (CVE-2026-152758),
        # and a trailing newline can match the wrong route (CVE-2026-155940).
        odd = any(c in ":\\" or ord(c) < 32 for c in scope["path"])

        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = message["headers"]
                names = {k.lower() for k, _ in headers}
                extra = {
                    b"content-security-policy": b"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                        b"img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; frame-src 'self' blob:; "
                        b"manifest-src 'self'; worker-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'self'",
                    b"x-content-type-options": b"nosniff", b"referrer-policy": b"no-referrer",
                    b"x-frame-options": b"SAMEORIGIN", b"x-robots-tag": b"noindex, nofollow",
                    b"permissions-policy": b"camera=(self), microphone=(), geolocation=(), payment=(), usb=()",
                    b"cross-origin-opener-policy": b"same-origin", b"cross-origin-resource-policy": b"same-origin",
                    b"cache-control": b"no-cache" if scope["path"].startswith("/static") else b"no-store",
                }
                if config.IS_HTTPS:
                    extra[b"strict-transport-security"] = b"max-age=31536000"
                headers.extend((k, v) for k, v in extra.items() if k not in names)
            await send(message)

        await (JSONResponse({"error": "Not found."}, 404) if odd else self.app)(scope, receive, wrapped)


@contextlib.asynccontextmanager
async def lifespan(app):
    delivery.hub.loop = asyncio.get_running_loop()
    delivery.start()
    yield
    delivery.stop()


def create_app():
    db.init()
    with db.reading() as con:
        if needs_setup(con):
            print(f"\n  First-time setup. Open this address in your browser:\n\n    {config.BASE_URL}/#/setup/{setup_key()}\n", flush=True)
        else:
            print(f"\n  The receipt system is running at {config.BASE_URL}\n  Records are kept in {config.DATA_DIR}\n\n  Leave this window open.\n", flush=True)
    async def worker(request):
        return FileResponse(STATIC / "sw.js", media_type="text/javascript")

    app = Starlette(lifespan=lifespan, routes=[
        Route("/", index), Route("/sw.js", worker), Route("/v", lambda r: RedirectResponse("/v/")), Route("/v/", verify_page),
        Route("/v/{code}", verify_page), Route("/api/events", events), *routes,
        Mount("/static", StaticFiles(directory=STATIC))])
    app.add_middleware(SecurityHeaders)
    return app
