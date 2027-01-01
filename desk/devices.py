"""Device records: identity checks, warranty dates, repeat-sale detection and lookups."""
import base64
import binascii
import calendar
import hashlib
import io
import re
from datetime import date, timedelta

from PIL import Image

TIERS = {"new": "Brand-new", "used": "Used"}


def imei_ok(imei):
    """15 digits whose last one matches the standard (Luhn) check digit."""
    if not re.fullmatch(r"\d{15}", imei) or len(set(imei)) == 1:
        return False
    total = 0
    for i, ch in enumerate(imei):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def warranty_until(purchased, tier, settings):
    """Brand-new cover runs in calendar months, used cover in days. The last day is included."""
    if tier == "used":
        return purchased + timedelta(days=settings["warranty_used_days"])
    month = purchased.month - 1 + settings["warranty_new_months"]
    year, month = purchased.year + month // 12, month % 12 + 1
    return date(year, month, min(purchased.day, calendar.monthrange(year, month)[1]))


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def used_label(days):
    return plural(days // 7, "week") + f" ({days} days)" if days % 7 == 0 and days else plural(days, "day")


def terms(settings):
    """The warranty terms as (heading, text) pairs, durations first after the cover clause."""
    pairs = []
    for line in settings["warranty_terms"].splitlines():
        head, _, text = line.partition(":")
        pairs.append((head.strip(), text.strip()) if text.strip() else ("", line.strip()))
    period = ("Period", f"Brand-new devices: {plural(settings['warranty_new_months'], 'month')} from the date of purchase. "
              f"Used devices: {used_label(settings['warranty_used_days'])} from the date of purchase.")
    return [list(p) for p in pairs[:1] + [period] + pairs[1:]]


def dated(device, purchased, settings, day_label):
    until = warranty_until(purchased, device["tier"], settings)
    return {**device, "purchase_date": purchased.isoformat(), "purchase_label": day_label(purchased),
            "warranty_until": until.isoformat(), "warranty_label": day_label(until)}


def parse(raw, label, settings, today, clean, problem, day_label):
    model = clean(raw.get("model"), f"Model for {label}", 80, True)
    serial = clean(raw.get("serial"), f"Serial number for {label}", 40).upper().replace(" ", "")
    imei = re.sub(r"[\s\-/]", "", str(raw.get("imei") or ""))
    if imei and not re.fullmatch(r"\d{15}", imei):
        raise problem(f"The IMEI for {model} must be exactly 15 digits. Dial *#06# on the phone to see it.")
    if imei and not imei_ok(imei):
        raise problem(f"The IMEI for {model} is not a valid number. A digit is probably mistyped. Dial *#06# and compare.")
    if not imei and not serial:
        raise problem(f"Enter the IMEI or the serial number for {model}, so it can be identified later.")
    tier = raw.get("tier")
    if tier not in TIERS:
        raise problem(f"Choose brand-new or used for {model}.")
    condition = clean(raw.get("condition"), f"Condition of {model}", 200, True)
    battery = None
    if tier == "used":
        percent = str(raw.get("battery") or "").replace("%", "").strip()
        if percent and not (percent.isascii() and percent.isdigit() and 1 <= int(percent) <= 100):
            raise problem(f"Battery health for {model} must be a whole number from 1 to 100.")
        battery = int(percent) if percent else None
    try:
        purchased = date.fromisoformat(str(raw.get("purchase_date") or today.isoformat()))
    except ValueError:
        raise problem(f"The date of purchase for {model} is not valid.")
    if purchased > today:
        raise problem(f"The date of purchase for {model} is in the future.")
    if (today - purchased).days > 3660:
        raise problem(f"The date of purchase for {model} is too long ago.")
    return dated({"model": model, "serial": serial, "imei": imei, "tier": tier, "condition": condition, "battery": battery},
                 purchased, settings, day_label)


def parse_phone(raw, label, clean, problem):
    """A phone on an invoice: what is offered, not which one. The IMEI goes on the receipt, when one is handed over."""
    model = clean(raw.get("model"), f"Model for {label}", 80, True)
    if raw.get("tier") not in TIERS:
        raise problem(f"Choose brand-new or used for {model}.")
    return {"model": model, "tier": raw["tier"]}


def phone_label(phone):
    return "New phone" if phone["tier"] == "new" else "Used phone"


def identity(device):
    return ", ".join(v for v in (f"IMEI {device['imei']}" if device["imei"] else "",
                                 f"serial {device['serial']}" if device["serial"] else "") if v)


def summary(snap):
    """One line naming every device on a document, for alerts."""
    return "; ".join(f"{i['device']['model']} ({identity(i['device'])})" if i.get("device") else f"{i['phone']['model']} ({phone_label(i['phone']).lower()})"
                     for i in snap["items"] if i.get("device") or i.get("phone"))


def store(con, doc_id, snap):
    for item in snap["items"]:
        if d := item.get("device"):
            con.execute("INSERT INTO devices (doc_id, model, serial, imei, tier, condition, battery, purchase_date, warranty_until) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (doc_id, d["model"], d["serial"], d["imei"], d["tier"],
                                                     d["condition"], d.get("battery"), d["purchase_date"], d["warranty_until"]))


SOLD = """
SELECT v.*, d.number, d.status, d.parent_id, d.issued_at, d.staff_id, d.staff_name, d.issuer_code, d.customer_name, d.iss_code,
  (SELECT COALESCE(SUM(c.total), 0) >= d.amount_paid FROM documents c
   WHERE c.parent_id = d.id AND c.type = 'credit_note' AND c.status = 'issued') refunded
FROM devices v JOIN documents d ON d.id = v.doc_id WHERE d.type = 'receipt'"""


def earlier_sales(con, snap, parent_id):
    """Active receipts that already carry one of these devices, ignoring instalments on the same invoice."""
    found = []
    for item in snap["items"]:
        d = item.get("device")
        if not d:
            continue
        rows = con.execute(SOLD + " AND d.status = 'issued' AND ((? <> '' AND v.imei = ?) OR (? <> '' AND v.serial = ?)) "
                           "ORDER BY d.id DESC", (d["imei"], d["imei"], d["serial"], d["serial"])).fetchall()
        for r in rows:
            if not r["refunded"] and not (parent_id and r["parent_id"] == parent_id):
                found.append((d["model"], r["number"]))
                break
    return found


def status(row, today):
    if row["status"] == "void":
        return "void"
    if row["refunded"]:
        return "refunded"
    return "covered" if row["warranty_until"] >= today else "expired"


def find(con, text, today, user, day_label):
    """The owner can search on anything. Staff must enter a full IMEI or serial number, and for sales by
    a colleague they see the device but not the customer."""
    text = " ".join(str(text or "").split())[:80]
    compact = re.sub(r"[\s\-/]", "", text).upper()
    owner = user["role"] == "owner"
    if owner:
        like = "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"
        tight = "%" + re.sub(r"([\\%_])", r"\\\1", compact) + "%"
        rows = con.execute(SOLD + " AND (v.imei LIKE ? ESCAPE '\\' OR v.serial LIKE ? ESCAPE '\\' OR v.model LIKE ? ESCAPE '\\' "
                           "OR d.customer_name LIKE ? ESCAPE '\\') ORDER BY v.id DESC LIMIT 100", (tight, tight, like, like))
    elif len(compact) >= 4:
        rows = con.execute(SOLD + " AND (v.imei = ? OR v.serial = ?) ORDER BY v.id DESC LIMIT 20", (compact, compact))
    else:
        rows = []
    out = []
    for r in rows:
        mine = owner or r["staff_id"] == user["id"]
        out.append({"doc_id": r["doc_id"] if mine else None, "number": r["number"], "model": r["model"], "serial": r["serial"],
                    "imei": r["imei"], "tier": TIERS[r["tier"]], "condition": r["condition"], "battery": r["battery"],
                    "purchased": day_label(date.fromisoformat(r["purchase_date"])),
                    "warranty": day_label(date.fromisoformat(r["warranty_until"])), "state": status(r, today.isoformat()),
                    "staff": f"{r['staff_name']} ({r['issuer_code']})", "customer": r["customer_name"] if mine else ""})
    return out


def parse_signature(data, problem):
    """Re-encodes the drawn signature as dark ink on a clear background, cropped to the strokes."""
    if not data:
        return None
    try:
        head, _, body = str(data).partition(",")
        if head != "data:image/png;base64" or len(body) > 1_400_000:
            raise ValueError
        img = Image.open(io.BytesIO(base64.b64decode(body, validate=True)), formats=("PNG",))
        if img.width * img.height > 6_000_000:
            raise ValueError
        alpha = img.convert("RGBA").getchannel("A")
    except (binascii.Error, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise problem("The signature could not be read. Clear it and sign again.")
    box = alpha.getbbox()
    if not box or box[2] - box[0] < 12 or box[3] - box[1] < 4:
        raise problem("The signature is empty or too small. Ask the customer to sign again.")
    alpha = alpha.crop(box)
    alpha.thumbnail((900, 300))
    ink = Image.new("RGBA", alpha.size, (24, 34, 48, 0))
    ink.putalpha(alpha)
    out = io.BytesIO()
    ink.save(out, "PNG")
    return hashlib.sha256(out.getvalue()).hexdigest(), out.getvalue()
