"""Issuing, voiding and crediting documents. Every rule about money and locking lives here."""
import hashlib
import json
import re
import secrets
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from . import config, delivery, devices, pdf, stock
from .db import audit, get_settings, now
from .money import CURRENCIES, decimal, fmt, plain, to_minor, whole
from .security import chain_hash

PREFIX = {"invoice": "ST-INV", "receipt": "ST-RCT", "credit_note": "ST-CRN"}
NOUN = {"invoice": "Invoice", "receipt": "Receipt", "credit_note": "Credit note"}
METHODS = ["Cash", "Bank transfer", "Card / POS", "Mobile money", "Cheque", "Other"]
BUSINESS_KEYS = ("business_name", "address", "phone", "email", "website", "tax_id", "cac_number", "payment_other", "terms", "thank_you", "logo")
HASHED = ("type", "number", "iss_code", "share_token", "staff_id", "staff_name", "issuer_code", "customer_name",
          "customer_email", "customer_phone", "currency", "subtotal", "tax", "total", "amount_paid", "issued_at",
          "local_date", "timezone", "due_date", "parent_id", "snapshot", "pdf_sha")
EMAIL = re.compile(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+")


class Problem(Exception):
    """A request that cannot be done, with a message meant for the person using the app."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def clean(value, label, limit, required=False, multiline=False):
    text = unicodedata.normalize("NFC", str(value if value is not None else ""))
    if multiline:
        text = "\n".join(" ".join(ln.split()) for ln in text.splitlines() if ln.strip())
    else:
        text = " ".join(text.split())
    if required and not text:
        raise Problem(f"{label} is required.")
    if len(text) > limit:
        raise Problem(f"{label} must be {limit} characters or fewer.")
    bad = pdf.unprintable(text)
    if bad:
        raise Problem(f"{label} has characters that cannot be printed on the PDF: {' '.join(bad[:5])}")
    return text


def clean_email(value, label="Email", required=False):
    text = clean(value, label, 200, required)
    if text and not EMAIL.fullmatch(text):
        raise Problem(f"{label} does not look like an email address.")
    return text


def tz_of(settings):
    return ZoneInfo(settings["timezone"])


def _day(d):
    return f"{d.day} {d:%B %Y}"


def _time_label(local):
    offset = local.strftime("%z")
    offset = f"UTC{offset[:3]}:{offset[3:]}"
    zone = local.tzname()
    zone = f"{zone} ({offset})" if zone and zone[0].isalpha() and zone != "UTC" else offset
    return f"{local.day} {local:%b %Y, %H:%M} {zone}"


# ------------------------------------------------------------ balances

def standing(con, doc):
    """What has been paid and credited against a document, ignoring voided records."""
    rows = con.execute("SELECT type, total, amount_paid FROM documents WHERE parent_id = ? AND status = 'issued'",
                       (doc["id"],)).fetchall()
    paid = sum(r["amount_paid"] for r in rows if r["type"] == "receipt")
    credited = sum(r["total"] for r in rows if r["type"] == "credit_note")
    return paid, credited


def state(con, doc, today):
    if doc["status"] == "void":
        return "void", 0
    paid, credited = standing(con, doc)
    if doc["type"] == "invoice":
        balance = doc["total"] - paid - credited
        if balance <= 0:
            return ("credited" if credited >= doc["total"] else "paid"), 0
        if doc["due_date"] and doc["due_date"] < today:
            return "overdue", balance
        return ("part paid" if paid else "unpaid"), balance
    if doc["type"] == "receipt":
        if credited >= doc["amount_paid"]:
            return "refunded", 0
        return ("part refunded" if credited else "issued"), 0
    return "issued", 0


# ------------------------------------------------------------ issuing

def _parse_items(raw, currency, settings, today, kind):
    if not isinstance(raw, list) or not raw:
        raise Problem("Add at least one item.")
    if len(raw) > 100:
        raise Problem("A document can hold up to 100 items.")
    items = []
    for i, row in enumerate(raw, 1):
        if not isinstance(row, dict):
            raise Problem(f"Item {i} is not valid.")
        device = phone = None
        if isinstance(row.get("device"), dict) and kind == "invoice":
            phone = devices.parse_phone(row["device"], f"device {i}", clean, Problem)
            row = {**row, "qty": "1", "description": phone["model"]}
        elif isinstance(row.get("device"), dict):
            device = devices.parse(row["device"], f"device {i}", settings, today, clean, Problem, _day)
            row = {**row, "qty": "1", "description": device["model"]}  # one serial number, one row
        try:
            qty = decimal(row.get("qty", ""), f"Quantity for item {i}")
            price = to_minor(row.get("price", ""), currency, f"Price for item {i}")
        except ValueError as e:
            raise Problem(str(e))
        if qty <= 0 or qty > 1_000_000 or qty != round(qty, 3):
            raise Problem(f"Quantity for item {i} must be more than 0, with up to 3 decimal places.")
        if price < 0:
            raise Problem(f"Price for item {i} cannot be negative.")
        items.append({"description": clean(row.get("description"), f"Description for item {i}", 300, True),
                      "qty": f"{qty.normalize():f}", "price": price, "total": whole(qty * price), **({"device": device} if device else {}), **({"phone": phone} if phone else {}),
                      **({"stock_id": int(row["stock_id"])} if not device and not phone and str(row.get("stock_id") or "").isdecimal() else {})})
    _no_twins(items)
    return items


def _no_twins(items):
    seen = [v for x in items if "device" in x for v in (x["device"]["imei"], x["device"]["serial"]) if v]
    if len(seen) != len(set(seen)):
        raise Problem("The same IMEI or serial number is on this document twice.")


def build(con, data, user, preview=False):
    """Validates a request and returns the document snapshot, without a number or issuance code."""
    settings = get_settings(con)
    kind = data.get("type")
    if kind not in ("invoice", "receipt"):
        raise Problem("Choose invoice or receipt.")
    local = datetime.now(timezone.utc).astimezone(tz_of(settings))
    parent, method, reference = None, "", ""
    previously_paid = credited = 0

    if kind == "receipt" and data.get("invoice_id"):
        parent = fetch(con, data["invoice_id"], user)
        if parent["type"] != "invoice" or parent["status"] == "void":
            raise Problem("A receipt can only be issued against an active invoice.")
        base = json.loads(parent["snapshot"])
        items, currency = base["items"], base["currency"]
        subtotal, tax_rate, tax_label = base["subtotal"], base["tax_rate"], base["tax_label"]
        tax, total, customer = base["tax"], base["total"], base["customer"]
        previously_paid, credited = standing(con, parent)
        items = _receipt_devices(con, items, parent, data, settings, local.date())
    else:
        currency = settings["currency"]
        items = _parse_items(data.get("items"), currency, settings, local.date(), kind)
        c = data.get("customer") if isinstance(data.get("customer"), dict) else {}
        customer = {"name": clean(c.get("name"), "Customer name", 120, True),
                    "address": clean(c.get("address"), "Customer address", 250, multiline=True),
                    "phone": clean(c.get("phone"), "Customer phone", 40),
                    "email": clean_email(c.get("email"), "Customer email")}
        subtotal = sum(i["total"] for i in items)
        tax_rate, tax_label = settings["tax_rate"], settings["tax_label"]
        tax = whole(Decimal(subtotal) * Decimal(tax_rate) / 100)
        total = subtotal + tax
    if total <= 0:
        raise Problem("The total must be more than zero.")

    amount_paid = balance = 0
    due = None
    if kind == "receipt":
        owed = total - previously_paid - credited
        if owed <= 0:
            raise Problem("This invoice is already settled.")
        raw = data.get("amount_paid")
        try:
            amount_paid = owed if raw in (None, "") else to_minor(raw, currency, "Amount received")
        except ValueError as e:
            raise Problem(str(e))
        if amount_paid <= 0:
            raise Problem("Amount received must be more than zero.")
        if amount_paid > owed:
            raise Problem(f"Amount received is more than the {fmt(owed, currency)} owed.")
        balance = owed - amount_paid
        method = data.get("method") or METHODS[0]
        if method not in METHODS:
            raise Problem("Choose a payment method from the list.")
        reference = clean(data.get("reference"), "Payment reference", 60)
    else:
        balance = total
        if data.get("due_date"):
            try:
                due = date.fromisoformat(str(data["due_date"]))
            except ValueError:
                raise Problem("The due date is not valid.")
            if due < local.date():
                raise Problem("The due date is in the past.")
        else:
            due = local.date() + timedelta(days=settings["due_days"])

    account = _account(settings, kind, method, str(data.get("account") or ""))
    has_device = any("device" in i for i in items)
    signature = devices.parse_signature(data.get("signature"), Problem) if kind == "receipt" else None
    if kind == "receipt" and has_device and settings["require_signature"] and not signature and not preview:
        raise Problem("The customer must sign before this receipt can be issued.")

    snap = _snapshot(settings, kind, local, user, customer, items, currency,
                     signature=signature[0] if signature else "",
                     subtotal=subtotal, tax_rate=tax_rate, tax_label=tax_label, tax=tax, total=total,
                     amount_paid=amount_paid, previously_paid=previously_paid, credited=credited, balance=balance,
                     account=account, method=method, reference=reference, note=clean(data.get("note"), "Note", 300, multiline=True),
                     due_date=due.isoformat() if due else None, due_label=_day(due) if due else "",
                     parent_number=parent["number"] if parent else "", reason="")
    repeats = devices.earlier_sales(con, snap, parent["id"] if parent else None) if kind == "receipt" else []
    if repeats and not preview and data.get("confirm_repeat") is not True:
        model, number = repeats[0]
        raise Problem(f"This {model} is already on receipt {number}. Continue only if you bought it back or took it as a trade-in.", 409)
    snap["flag"] = "Sold before on " + ", ".join(n for _, n in repeats) if repeats else ""
    return snap, parent, signature


def parse_account(row, currency):
    """Bank, account number and account name, or None when all three are empty."""
    row = row if isinstance(row, dict) else {}
    bank, name = clean(row.get("bank"), "Bank name", 60), clean(row.get("name"), "Name of account", 80)
    number = re.sub(r"[\s-]", "", clean(row.get("number"), "Account number", 40)).upper()
    if not (bank or name or number):
        return None
    if not (bank and name and number):
        raise Problem("Payment details need the bank name, account number and name of account.")
    if not re.fullmatch(r"[0-9]{10}" if currency == "NGN" else r"[0-9A-Z]{4,34}", number):
        raise Problem(f"The account number for {bank} " + ("must be exactly 10 digits." if currency == "NGN" else "is not valid."))
    return {"bank": bank, "number": number, "name": name}


def _account(settings, kind, method, number):
    """The bank details printed under Payment details. Staff pick from the accounts the owner has switched on."""
    if method == "Cash":
        return None
    usable = [a for a in settings["accounts"] if a["active"]]
    if number:
        account = next((a for a in usable if a["number"] == number), None)
        if not account:
            raise Problem("The owner has switched that account off. Choose another one.")
        return {k: account[k] for k in ("bank", "number", "name")}
    if method == "Bank transfer" and not usable:
        raise Problem("No bank account is switched on. Ask the owner to switch one on under Accounts.")
    if usable and (kind == "invoice" or method == "Bank transfer"):
        raise Problem("Choose the account the customer pays into.")
    return None


def _receipt_devices(con, items, parent, data, settings, today):
    """Cover starts when the sale completes, so the receipt sets the date of purchase, not the invoice.
    Later instalments keep the date on the first receipt."""
    if not any("device" in i or "phone" in i for i in items):
        return items
    first = con.execute("SELECT v.purchase_date FROM devices v JOIN documents d ON d.id = v.doc_id WHERE d.parent_id = ? "
                        "AND d.type = 'receipt' AND d.status = 'issued' ORDER BY d.id LIMIT 1", (parent["id"],)).fetchone()
    try:
        bought = date.fromisoformat(first[0] if first else str(data.get("purchase_date") or today.isoformat()))
    except ValueError:
        raise Problem("The date of purchase is not valid.")
    if bought > today or bought < date.fromisoformat(parent["local_date"]) and not first:
        raise Problem("The date of purchase must be between the invoice date and today.")
    known, given = _identified(con, parent["id"]), data.get("devices")
    given = list(given) if isinstance(given, list) else []
    out = []
    for n, item in enumerate(items):
        if "phone" in item:
            item = dict(item)
            phone = item.pop("phone")
            if known:
                item["device"] = known[n]["device"]
            else:
                raw = given.pop(0) if given else {}
                item["device"] = devices.parse({**(raw if isinstance(raw, dict) else {}), **phone, "purchase_date": bought.isoformat()},
                                               phone["model"], settings, today, clean, Problem, _day)
        if "device" in item:
            item = {**item, "device": devices.dated(item["device"], bought, settings, _day)}
        out.append(item)
    _no_twins(out)
    return out


def _identified(con, invoice_id):
    """The items on the first standing receipt for an invoice, which say exactly which phones were sold."""
    row = con.execute("SELECT snapshot FROM documents WHERE parent_id = ? AND type = 'receipt' AND status = 'issued' ORDER BY id LIMIT 1", (invoice_id,)).fetchone()
    return json.loads(row["snapshot"])["items"] if row else None


def _snapshot(settings, kind, local, user, customer, items, currency, **rest):
    return {"type": kind, "customer": customer, "items": items, "currency": currency, "layout": "B",
            "business": {k: settings[k] for k in BUSINESS_KEYS}, "warranty": devices.terms(settings), "timezone": settings["timezone"],
            "issuer": {"name": user["name"], "code": user["issuer_code"]},
            "issued_at": local.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "local_date": local.date().isoformat(), "date_label": _day(local), "time_label": _time_label(local), **rest}


def _asset(con, sha):
    row = con.execute("SELECT data FROM assets WHERE sha = ?", (sha or "",)).fetchone()
    return row["data"] if row else None


def _render(con, snap, stamp=None, signature=None):
    return pdf.render(snap, _asset(con, snap["business"]["logo"]), stamp, signature or _asset(con, snap.get("signature")))


def preview(con, data, user):
    snap, _, signature = build(con, data, user, True)
    return render_preview(con, snap, signature[1] if signature else None)


def render_preview(con, snap, signature=None):
    snap.update(number=f"{PREFIX[snap['type']]}-000000", iss_code="ISS-NOT-YET-ISSUED",
                verify_url=f"{config.BASE_URL}/v/")
    return _render(con, snap, ("PREVIEW",), signature)


def _commit(con, snap, parent, user, request_id, ip, signature=None):
    """Numbers, renders, chains and stores a document. Must run inside db.writing()."""
    kind = snap["type"]
    seq = con.execute("SELECT next FROM counters WHERE type = ?", (kind,)).fetchone()[0]
    con.execute("UPDATE counters SET next = next + 1 WHERE type = ?", (kind,))
    snap["number"] = f"{PREFIX[kind]}-{seq:06d}"
    stem = f"ISS-{user['issuer_code'].replace('-', '')}-{snap['local_date'].replace('-', '')}-"
    for attempt in range(60):  # 6 characters, 16 million a day per person, so codes cannot be found by guessing
        code = stem + secrets.token_hex(3 if attempt < 40 else 4).upper()
        if not con.execute("SELECT 1 FROM documents WHERE iss_code = ?", (code,)).fetchone():
            break
    snap["iss_code"], snap["verify_url"] = code, f"{config.BASE_URL}/v/{code}"
    if signature:
        con.execute("INSERT OR IGNORE INTO assets VALUES (?, 'image/png', ?)", signature)
    body = _render(con, snap, ("ORIGINAL COPY",))
    last = con.execute("SELECT hash FROM documents ORDER BY id DESC LIMIT 1").fetchone()
    previous = last["hash"] if last else ""
    row = {
        "type": kind, "number": snap["number"], "iss_code": code, "share_token": secrets.token_urlsafe(18),
        "request_id": request_id, "staff_id": user["id"], "staff_name": user["name"],
        "issuer_code": user["issuer_code"], "customer_name": snap["customer"]["name"],
        "customer_email": snap["customer"]["email"], "customer_phone": snap["customer"]["phone"],
        "currency": snap["currency"], "subtotal": snap["subtotal"], "tax": snap["tax"], "total": snap["total"],
        "amount_paid": snap["amount_paid"], "issued_at": snap["issued_at"], "local_date": snap["local_date"],
        "timezone": snap["timezone"], "due_date": snap["due_date"], "parent_id": parent["id"] if parent else None,
        "snapshot": json.dumps(snap, ensure_ascii=False, sort_keys=True), "pdf": body,
        "pdf_sha": hashlib.sha256(body).hexdigest(), "prev_hash": previous,
    }
    row["hash"] = chain_hash(previous, {k: row[k] for k in HASHED})
    cols = ",".join(row)
    cur = con.execute(f"INSERT INTO documents ({cols}) VALUES ({','.join(':' + k for k in row)})", row)
    doc = con.execute("SELECT * FROM documents WHERE id = ?", (cur.lastrowid,)).fetchone()
    devices.store(con, doc["id"], snap)
    stock.sold(con, doc, snap, user, Problem)
    named = devices.summary(snap)
    audit(con, user, f"{NOUN[kind]} issued", {
        **({"devices": named} if named else {}), **({"warning": snap["flag"]} if snap.get("flag") else {}),
        **({"signed": "customer signature captured"} if snap.get("signature") else {}),
        "customer": doc["customer_name"], "amount": fmt(headline_amount(doc), doc["currency"]),
        "issuance_code": code, "record": row["hash"], **({"paid_into": account_line(snap["account"])} if snap.get("account") else {}), **({"reason": snap["reason"]} if snap["reason"] else {})},
        doc["number"], ip)
    delivery.queue_owner_alert(con, doc, "issued", user["name"], user["issuer_code"], snap["reason"])
    return doc


def account_line(account):
    return f"{account['bank']} {account['number']}, {account['name']}"


def headline_amount(doc):
    return doc["amount_paid"] if doc["type"] == "receipt" else doc["total"]


def _request_id(data):
    rid = str(data.get("request_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", rid):
        raise Problem("This form is out of date. Reload the page and try again.")
    return rid


def _repeat(con, rid, user):
    """A double tap or a retry on a bad connection returns the first document, never a second one."""
    doc = con.execute("SELECT * FROM documents WHERE request_id = ?", (rid,)).fetchone()
    if doc and doc["staff_id"] != user["id"]:
        raise Problem("This form is out of date. Reload the page and try again.")
    return doc


def issue(con, data, user, ip):
    rid = _request_id(data)
    doc = _repeat(con, rid, user)
    if doc:
        return doc
    snap, parent, signature = build(con, data, user)
    doc = _commit(con, snap, parent, user, rid, ip, signature)
    if data.get("email_customer"):
        email_customer(con, doc, user, ip)
    return doc


def email_customer(con, doc, user, ip, to=None):
    to = clean_email(to or doc["customer_email"], "Customer email", required=True)
    if doc["status"] == "void":
        raise Problem("This document is void, so it cannot be sent.")
    delivery.queue(con, "customer_email", doc["id"], to, {})
    audit(con, user, "Emailed to customer", {"to": to}, doc["number"], ip)


def _reason(data):
    text = clean(data.get("reason"), "Reason", 200, True)
    if len(text) < 4:
        raise Problem("Give a short reason, so the record explains itself later.")
    return text


def void(con, doc_id, data, user, ip):
    doc = fetch(con, doc_id, user)
    settings = get_settings(con)
    if user["role"] != "owner" and not settings["staff_can_void"]:
        raise Problem("Only the owner can void documents.", 403)
    if doc["status"] == "void":
        raise Problem("This document is already void.")
    reason = _reason(data)
    child = con.execute("SELECT number FROM documents WHERE parent_id = ? AND status = 'issued' LIMIT 1",
                        (doc["id"],)).fetchone()
    if child:
        raise Problem(f"{child['number']} was issued against this document. Void that first.")
    con.execute("UPDATE documents SET status = 'void', void_reason = ?, void_at = ?, void_by = ? WHERE id = ?",
                (reason, now(), f"{user['name']} ({user['issuer_code']})", doc["id"]))
    audit(con, user, f"{NOUN[doc['type']]} voided", {
        "reason": reason, "customer": doc["customer_name"],
        "amount": fmt(headline_amount(doc), doc["currency"])}, doc["number"], ip)
    doc = con.execute("SELECT * FROM documents WHERE id = ?", (doc["id"],)).fetchone()
    stock.returned(con, doc, user)
    delivery.queue_owner_alert(con, doc, "voided", user["name"], user["issuer_code"], reason)
    return doc


def credit(con, doc_id, data, user, ip):
    if user["role"] != "owner":
        raise Problem("Only the owner can issue credit notes.", 403)
    rid = _request_id(data)
    repeat = _repeat(con, rid, user)
    if repeat:
        return repeat
    doc = fetch(con, doc_id, user)
    if doc["type"] == "credit_note" or doc["status"] == "void":
        raise Problem("Credit notes can only be issued against an active invoice or receipt.")
    reason = _reason(data)
    paid, credited = standing(con, doc)
    if doc["type"] == "invoice":
        limit = doc["total"] - paid - credited
        if limit <= 0:
            raise Problem("Nothing is left to credit on this invoice. To refund a payment, credit the receipt.")
    else:
        limit = doc["amount_paid"] - credited
        if limit <= 0:
            raise Problem("This receipt has already been fully credited.")
    try:
        total = to_minor(data.get("amount"), doc["currency"], "Credit amount")
    except ValueError as e:
        raise Problem(str(e))
    if total <= 0 or total > limit:
        raise Problem(f"Credit amount must be between {fmt(1, doc['currency'])} and {fmt(limit, doc['currency'])}.")
    base = json.loads(doc["snapshot"])
    tax = whole(Decimal(total) * base["tax"] / base["total"])  # the credited share of the tax
    settings = get_settings(con)
    local = datetime.now(timezone.utc).astimezone(tz_of(settings))
    snap = _snapshot(
        settings, "credit_note", local, user, base["customer"],
        [{"description": f"Credit against {doc['number']}", "qty": "1", "price": total - tax, "total": total - tax}],
        doc["currency"], subtotal=total - tax, tax_rate=base["tax_rate"], tax_label=base["tax_label"],
        tax=tax, total=total, amount_paid=0, previously_paid=0, credited=0, balance=0, account=None, method="", reference="",
        note="", due_date=None, due_label="", parent_number=doc["number"], reason=reason)
    return _commit(con, snap, doc, user, rid, ip)


# ------------------------------------------------------------ reading

def fetch(con, doc_id, user):
    """Staff only ever reach their own documents; anything else looks like it does not exist."""
    doc = None
    if str(doc_id).isdigit():
        doc = con.execute("SELECT * FROM documents WHERE id = ?", (int(doc_id),)).fetchone()
    if not doc or (user["role"] != "owner" and doc["staff_id"] != user["id"]):
        raise Problem("Document not found.", 404)
    return doc


def pdf_bytes(con, doc):
    """The exact file produced at issue, or the same content stamped VOID."""
    if doc["status"] != "void":
        return doc["pdf"]
    snap = json.loads(doc["snapshot"])
    return _render(con, snap, ("VOID", doc["void_reason"]))


def today(con):
    return datetime.now(tz_of(get_settings(con))).date()


def summary(con, doc, day=None):
    label, balance = state(con, doc, day or today(con).isoformat())
    snap = json.loads(doc["snapshot"])
    cur = doc["currency"]
    return {"id": doc["id"], "type": doc["type"], "number": doc["number"], "iss_code": doc["iss_code"],
            "customer": doc["customer_name"], "amount": fmt(headline_amount(doc), cur), "state": label,
            "balance": fmt(balance, cur), "time": snap["time_label"], "date": doc["local_date"],
            "staff": doc["staff_name"], "issuer_code": doc["issuer_code"],
            "devices": [i["device"]["model"] for i in snap["items"] if i.get("device")]}


def share_url(doc):
    return f"{config.BASE_URL}/d/{doc['share_token']}/{doc['number']}.pdf"


def detail(con, doc, user):
    snap = json.loads(doc["snapshot"])
    cur = doc["currency"]
    paid, credited = standing(con, doc)
    label, balance = state(con, doc, today(con).isoformat())
    settings = get_settings(con)
    kids = con.execute("SELECT * FROM documents WHERE parent_id = ? ORDER BY id", (doc["id"],)).fetchall()
    parent = con.execute("SELECT id, number FROM documents WHERE id = ?", (doc["parent_id"],)).fetchone()
    history = con.execute("SELECT at, actor, action, detail FROM audit WHERE doc_number = ? ORDER BY id",
                          (doc["number"],)).fetchall()
    sends = con.execute("SELECT kind, target, status, error, sent_at, created_at FROM outbox WHERE doc_id = ? "
                        "AND (kind = 'customer_email' OR ?) ORDER BY id DESC",
                        (doc["id"], user["role"] == "owner")).fetchall()
    creditable = 0
    if doc["status"] == "issued" and doc["type"] != "credit_note":
        creditable = (doc["total"] - paid if doc["type"] == "invoice" else doc["amount_paid"]) - credited
    has_children = any(k["status"] == "issued" for k in kids)
    return {
        **summary(con, doc), "customer_details": snap["customer"], "share_url": share_url(doc),
        "currency": cur, "balance_plain": plain(balance, cur), "has_balance": balance > 0,
        "total": fmt(doc["total"], cur), "tax": fmt(doc["tax"], cur), "due": snap["due_label"],
        "devices_full": [{**i["device"], "tier": devices.TIERS[i["device"]["tier"]]} for i in snap["items"] if i.get("device")],
        "phones": [{**i["phone"], "tier_label": devices.TIERS[i["phone"]["tier"]]} for i in snap["items"] if i.get("phone")],
        "phones_known": [{**i["device"], "tier": devices.TIERS[i["device"]["tier"]]} for i in (_identified(con, doc["id"]) or []) if i.get("device")] if doc["type"] == "invoice" else [],
        "signed": bool(snap.get("signature")), "flag": snap.get("flag", ""), "account": account_line(snap["account"]) if snap.get("account") else "", "method": snap["method"], "reference": snap["reference"], "reason": snap["reason"],
        "void": {"reason": doc["void_reason"], "by": doc["void_by"], "at": doc["void_at"]} if doc["status"] == "void" else None,
        "related": [summary(con, k) for k in kids], "parent": dict(parent) if parent else None,
        "history": [{**dict(h), "detail": json.loads(h["detail"])} for h in history],
        "deliveries": [dict(s) for s in sends],
        "can": {"void": doc["status"] == "issued" and not has_children
                and (user["role"] == "owner" or settings["staff_can_void"]),
                "credit": user["role"] == "owner" and creditable > 0,
                "receipt": doc["type"] == "invoice" and balance > 0},
        "creditable": plain(creditable, cur), "creditable_label": fmt(creditable, cur),
    }


def search(con, user, params, limit=50, everything=False):
    where, args = [], []
    if user["role"] != "owner":
        where.append("staff_id = ?")
        args.append(user["id"])
    elif str(params.get("staff", "")).isdigit():
        where.append("staff_id = ?")
        args.append(int(params["staff"]))
    if params.get("type") in PREFIX:
        where.append("type = ?")
        args.append(params["type"])
    for key, op in (("from", ">="), ("to", "<=")):
        if re.fullmatch(r"\d{4}-\d\d-\d\d", params.get(key, "")):
            where.append(f"local_date {op} ?")
            args.append(params[key])
    q = " ".join(str(params.get("q", "")).split())[:100]
    if q:
        like = "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"
        cols = ("number", "iss_code", "customer_name", "customer_email", "customer_phone", "staff_name", "issuer_code",
                "json_extract(snapshot, '$.reference')")
        where.append("(" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in cols) +
                     " OR EXISTS (SELECT 1 FROM json_each(snapshot, '$.items') i "
                     "WHERE json_extract(i.value, '$.description') LIKE ? ESCAPE '\\' "
                     "OR json_extract(i.value, '$.device.imei') LIKE ? ESCAPE '\\' "
                     "OR json_extract(i.value, '$.device.serial') LIKE ? ESCAPE '\\'))")
        args += [like] * (len(cols) + 3)
    day = today(con).isoformat()
    paid = ("(SELECT COALESCE(SUM(CASE k.type WHEN 'receipt' THEN k.amount_paid ELSE k.total END), 0) "
            "FROM documents k WHERE k.parent_id = documents.id AND k.status = 'issued')")
    status = params.get("status")
    if status == "void":
        where.append("status = 'void'")
    elif status in ("open", "overdue"):
        where.append(f"status = 'issued' AND type = 'invoice' AND total > {paid}")
        if status == "overdue":
            where.append("due_date < ?")
            args.append(day)
    elif status == "paid":
        where.append(f"status = 'issued' AND type = 'invoice' AND total <= {paid}")
    clause = " WHERE " + " AND ".join(where) if where else ""
    count = con.execute(f"SELECT COUNT(*) FROM documents{clause}", args).fetchone()[0]
    page = max(1, int(params["page"])) if str(params.get("page", "")).isdigit() else 1
    page = min(page, 1_000_000)
    tail = "" if everything else f" LIMIT {limit} OFFSET {(page - 1) * limit}"
    rows = con.execute(f"SELECT * FROM documents{clause} ORDER BY id DESC{tail}", args).fetchall()
    return {"count": count, "page": page, "pages": max(1, -(-count // limit)),
            "rows": rows if everything else [summary(con, r, day) for r in rows]}


def overview(con):
    settings = get_settings(con)
    cur, day = settings["currency"], today(con)
    start = (day - timedelta(days=29)).isoformat()
    month = day.replace(day=1).isoformat()
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0] or 0
    received = "SELECT SUM(amount_paid) FROM documents WHERE type='receipt' AND status='issued' AND currency=? AND local_date>=?"
    refunds = ("SELECT SUM(c.total) FROM documents c JOIN documents p ON p.id = c.parent_id WHERE c.type='credit_note' "
               "AND c.status='issued' AND p.type='receipt' AND c.currency=? AND c.local_date>=?")
    owed = overdue = open_count = 0
    for inv in con.execute("SELECT * FROM documents WHERE type='invoice' AND status='issued' AND currency=?", (cur,)):
        label, balance = state(con, inv, day.isoformat())
        owed += balance
        open_count += balance > 0
        overdue += balance if label == "overdue" else 0
    by_day = {r[0]: r[1] for r in con.execute(
        "SELECT local_date, SUM(amount_paid) FROM documents WHERE type='receipt' AND status='issued' AND currency=? "
        "AND local_date>=? GROUP BY local_date", (cur, start))}
    days = [(day - timedelta(days=29 - i)).isoformat() for i in range(30)]
    staff = con.execute(
        "SELECT u.id, u.name, u.issuer_code, SUM(d.type='invoice' AND d.status='issued') invoices, "
        "SUM(d.type='receipt' AND d.status='issued') receipts, SUM(d.status='void') voids, "
        "SUM(CASE WHEN d.type='receipt' AND d.status='issued' AND d.currency=? THEN d.amount_paid ELSE 0 END) received "
        "FROM users u JOIN documents d ON d.staff_id = u.id AND d.local_date >= ? GROUP BY u.id ORDER BY received DESC, u.name",
        (cur, start)).fetchall()
    other = one("SELECT COUNT(*) FROM documents WHERE currency <> ?", cur)
    sold = ("SELECT COUNT(*) FROM devices v JOIN documents d ON d.id = v.doc_id WHERE d.type='receipt' AND d.status='issued' "
            "AND v.id = (SELECT MIN(w.id) FROM devices w JOIN documents e ON e.id = w.doc_id WHERE e.type='receipt' AND e.status='issued' "
            "AND w.imei = v.imei AND w.serial = v.serial AND COALESCE(e.parent_id, -e.id) = COALESCE(d.parent_id, -d.id))")
    return {
        "devices_month": one(sold + " AND d.local_date >= ?", month), "under_warranty": one(sold + " AND v.warranty_until >= ?", day.isoformat()),
        "currency": cur, "today": fmt(one(received, cur, day.isoformat()), cur),
        "month": fmt(one(received, cur, month) - one(refunds, cur, month), cur),
        "refunded_month": fmt(one(refunds, cur, month), cur),
        "owed": fmt(owed, cur), "open_invoices": open_count, "overdue": fmt(overdue, cur), "has_overdue": overdue > 0,
        "days": [{"date": d, "value": by_day.get(d, 0), "label": fmt(by_day.get(d, 0), cur)} for d in days],
        "staff": [{**dict(s), "received": fmt(s["received"], cur)} for s in staff],
        "other_currency_documents": other,
        "recent": [summary(con, r) for r in con.execute("SELECT * FROM documents ORDER BY id DESC LIMIT 8")],
    }


def public_view(con, code):
    """What anyone holding a document may confirm. The customer's name is masked."""
    code = re.sub(r"\s", "", str(code)).upper()
    doc = con.execute("SELECT * FROM documents WHERE iss_code = ?", (code,)).fetchone()
    if not doc:
        return None
    snap = json.loads(doc["snapshot"])
    masked = " ".join(w[0] + "•" * min(len(w) - 1, 6) for w in doc["customer_name"].split())
    label, _ = state(con, doc, today(con).isoformat())
    return {"business": snap["business"]["business_name"], "type": NOUN[doc["type"]], "number": doc["number"],
            "iss_code": doc["iss_code"], "issued_by": f"{doc['staff_name']} ({doc['issuer_code']})",
            "time": snap["time_label"], "customer": masked, "amount": fmt(headline_amount(doc), doc["currency"]),
            "void": doc["status"] == "void", "state": label,
            "devices": [{"model": d["model"], "identity": ", ".join(f"{n} ending {d[k][-4:]}" for n, k in (("IMEI", "imei"), ("serial", "serial")) if d[k]),
                         "warranty": f"{devices.TIERS[d['tier']]}, covered to {d['warranty_label']}"}
                        for d in (i.get("device") for i in snap["items"]) if d]}


def check_integrity(con):
    """Walks both chains and compares voids with the audit log. Returns a list of problems."""
    problems, previous, voids, issued = [], "", {}, {}
    for a in con.execute("SELECT * FROM audit ORDER BY id"):
        entry = {k: a[k] for k in ("at", "actor", "actor_code", "action", "doc_number", "detail", "ip")}
        if a["prev_hash"] != previous or chain_hash(previous, entry) != a["hash"]:
            problems.append(f"Audit entry {a['id']} was changed, or an entry before it was removed.")
        previous = a["hash"]
        if a["action"].endswith(" voided"):
            voids[a["doc_number"]] = json.loads(a["detail"]).get("reason")
        elif a["action"].endswith(" issued") and a["doc_number"]:
            issued[a["doc_number"]] = json.loads(a["detail"]).get("record")
    previous, count = "", 0
    known = {}
    for v in con.execute("SELECT * FROM devices ORDER BY id"):
        known.setdefault(v["doc_id"], []).append([v[k] for k in ("model", "serial", "imei", "tier", "condition", "battery", "purchase_date", "warranty_until")])
    for d in con.execute("SELECT * FROM documents ORDER BY id"):
        count += 1
        if d["prev_hash"] != previous or chain_hash(previous, {k: d[k] for k in HASHED}) != d["hash"]:
            problems.append(f"{d['number']} was changed after it was issued, or a document before it was removed.")
        if hashlib.sha256(d["pdf"]).hexdigest() != d["pdf_sha"]:
            problems.append(f"The stored PDF for {d['number']} was changed.")
        snap = json.loads(d["snapshot"])
        printed = [[i["device"].get(k) for k in ("model", "serial", "imei", "tier", "condition", "battery", "purchase_date", "warranty_until")]
                   for i in snap["items"] if i.get("device")]
        if printed != known.pop(d["id"], []):
            problems.append(f"The device records for {d['number']} do not match the document.")
        if snap.get("signature") and hashlib.sha256(_asset(con, snap["signature"]) or b"").hexdigest() != snap["signature"]:
            problems.append(f"The signature on {d['number']} was changed.")
        if issued.pop(d["number"], None) != d["hash"]:
            problems.append(f"{d['number']} does not match its entry in the audit log.")
        if (d["status"] == "void") != (d["number"] in voids) or (d["status"] == "void" and voids[d["number"]] != d["void_reason"]):
            problems.append(f"The void status of {d['number']} does not match the audit log.")
        previous = d["hash"]
    problems += [f"{n} is in the audit log but missing from the register." for n in issued]
    return count, problems
