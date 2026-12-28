"""What is in the shop. Quantities are never typed over: every change is a line in stock_moves, with who and why."""
import re
from decimal import Decimal

from . import devices
from .db import audit, get_settings, now
from .money import fmt, plain, to_minor

LEFT = "(SELECT COALESCE(SUM(m.change), 0) FROM stock_moves m WHERE m.stock_id = s.id)"
MAX_QTY = 100_000


def _move(con, stock_id, change, reason, user, doc_id=None):
    con.execute("INSERT INTO stock_moves (stock_id, change, reason, doc_id, actor, actor_code, at) VALUES (?,?,?,?,?,?,?)",
                (stock_id, change, reason, doc_id, user["name"], user["issuer_code"], now()))


def _whole(value, label, problem):
    text = str(value or "").replace(",", "").strip()
    if not re.fullmatch(r"[0-9]{1,6}", text) or not 1 <= int(text) <= MAX_QTY:
        raise problem(f"{label} must be a whole number of at least 1.")
    return int(text)


def _price(value, currency, problem):
    try:
        price = to_minor(value, currency, "Selling price")
    except ValueError as e:
        raise problem(str(e))
    if price < 0:
        raise problem("Selling price cannot be negative.")
    return price


def fetch(con, stock_id, problem):
    row = con.execute(f"SELECT s.*, {LEFT} qty FROM stock s WHERE s.id = ?", (stock_id,)).fetchone()
    if not row:
        raise problem("Stock item not found.", 404)
    return row


def _find_device(con, imei, serial):
    return con.execute(f"SELECT s.*, {LEFT} qty FROM stock s WHERE s.kind = 'device' AND ((? <> '' AND s.imei = ?) OR (? <> '' AND s.serial = ?)) "
                       f"AND {LEFT} > 0 ORDER BY s.id LIMIT 1", (imei, imei, serial, serial)).fetchone()


def _find_item(con, name):
    for row in con.execute(f"SELECT s.*, {LEFT} qty FROM stock s WHERE s.kind = 'item' ORDER BY s.id"):
        if row["name"].casefold() == name.casefold():
            return row
    return None


def add(con, data, user, ip, today, clean, problem, day_label):
    settings = get_settings(con)
    currency, kind = settings["currency"], data.get("kind")
    d = {"serial": "", "imei": "", "tier": "", "condition": "", "battery": None}
    if kind == "device":
        d = devices.parse({**data, "purchase_date": None}, "this device", settings, today, clean, problem, day_label)
        name, qty = d["model"], 1
        if _find_device(con, d["imei"], d["serial"]):
            raise problem(f"This {name} is already in stock. The IMEI or serial number is on the list.")
    elif kind == "item":
        name, qty = clean(data.get("name"), "Item name", 80, True), _whole(data.get("qty"), "Quantity", problem)
        if _find_item(con, name):
            raise problem(f"{name} is already on the list. Use Add more on that line instead.")
    else:
        raise problem("Choose a device or an accessory.")
    storage = clean(data.get("storage"), "Storage", 20).upper().replace(" ", "") if kind == "device" else ""
    supplier = clean(data.get("supplier"), "Supplier", 80, True)
    price = _price(data.get("price"), currency, problem)
    cur = con.execute("INSERT INTO stock (kind, name, storage, supplier, serial, imei, tier, condition, battery, currency, price, added_by, added_code, added_at) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (kind, name, storage, supplier, d["serial"], d["imei"], d["tier"], d["condition"], d["battery"],
                                                         currency, price, user["name"], user["issuer_code"], now()))
    _move(con, cur.lastrowid, qty, "Registered", user)
    audit(con, user, "Stock registered", {"item": f"{name} {storage}".strip(), "quantity": qty, "supplier": supplier, "price": fmt(price, currency),
                                         **({"identity": devices.identity(d)} if kind == "device" else {})}, ip=ip)
    return cur.lastrowid


def add_more(con, stock_id, data, user, ip, problem):
    row = fetch(con, stock_id, problem)
    if row["kind"] != "item":
        raise problem("Each phone or device is registered on its own, because each has its own IMEI.")
    qty = _whole(data.get("qty"), "Quantity", problem)
    if row["qty"] + qty > MAX_QTY:
        raise problem("That quantity is too large.")
    _move(con, row["id"], qty, "Restocked", user)
    audit(con, user, "Stock added", {"item": row["name"], "quantity": qty, "now_left": row["qty"] + qty}, ip=ip)


def remove(con, stock_id, data, user, ip, clean, problem):
    row = fetch(con, stock_id, problem)
    qty = 1 if row["kind"] == "device" else _whole(data.get("qty"), "Quantity", problem)
    if qty > row["qty"]:
        raise problem(f"Only {row['qty']} left, so {qty} cannot be removed.")
    reason = clean(data.get("reason"), "Reason", 200, True)
    if len(reason) < 4:
        raise problem("Give a short reason, so the record explains itself later.")
    _move(con, row["id"], -qty, reason, user)
    audit(con, user, "Stock removed", {"item": row["name"], "quantity": qty, "reason": reason, "now_left": row["qty"] - qty}, ip=ip)


def set_price(con, stock_id, data, user, ip, problem):
    row = fetch(con, stock_id, problem)
    price = _price(data.get("price"), row["currency"], problem)
    con.execute("UPDATE stock SET price = ? WHERE id = ?", (price, row["id"]))
    audit(con, user, "Stock price changed", {"item": row["name"], "price": {"from": fmt(row["price"], row["currency"]),
                                                                          "to": fmt(price, row["currency"])}}, ip=ip)


# ------------------------------------------------------------ sales

def _group(con, doc):
    """The receipts that make up one sale: instalments on the same invoice count as one."""
    if doc["parent_id"]:
        return [r["id"] for r in con.execute("SELECT id FROM documents WHERE parent_id = ? AND type = 'receipt'", (doc["parent_id"],))]
    return [doc["id"]]


def _taken(con, ids):
    marks = ",".join("?" * len(ids))
    return con.execute(f"SELECT stock_id, SUM(change) net FROM stock_moves WHERE doc_id IN ({marks}) GROUP BY stock_id HAVING net <> 0", ids).fetchall()


def sold(con, doc, snap, user, problem):
    """Takes the items on a new receipt off the list. Anything that was never registered is simply left alone."""
    if doc["type"] != "receipt" or _taken(con, _group(con, doc)):
        return
    for item in snap["items"]:
        d = item.get("device")
        if d:
            row, qty = _find_device(con, d["imei"], d["serial"]), 1
        else:
            row = None
            if item.get("stock_id"):
                row = con.execute(f"SELECT s.*, {LEFT} qty FROM stock s WHERE s.id = ? AND s.kind = 'item'", (item["stock_id"],)).fetchone()
            row, qty = row or _find_item(con, item["description"]), Decimal(item["qty"])
        if not row:
            continue
        if qty != int(qty):
            raise problem(f"{row['name']} is counted in stock, so its quantity must be a whole number.")
        if qty > row["qty"]:
            raise problem(f"Only {row['qty']} of {row['name']} left in stock. If more have arrived, add them under Stock first.")
        _move(con, row["id"], -int(qty), f"Sold on {doc['number']}", user, doc["id"])


def returned(con, doc, user):
    """Puts items back when a receipt is voided, unless another instalment for the same sale still stands."""
    if doc["type"] != "receipt":
        return
    ids = _group(con, doc)
    marks = ",".join("?" * len(ids))
    if con.execute(f"SELECT 1 FROM documents WHERE id IN ({marks}) AND status = 'issued'", ids).fetchone():
        return
    for r in _taken(con, ids):
        _move(con, r["stock_id"], -r["net"], f"{doc['number']} was voided", user, doc["id"])


# ------------------------------------------------------------ reading

def _row(r):
    return {"id": r["id"], "kind": r["kind"], "name": r["name"], "storage": r["storage"], "supplier": r["supplier"], "serial": r["serial"], "imei": r["imei"], "tier": r["tier"],
            "tier_label": devices.TIERS.get(r["tier"], ""), "condition": r["condition"], "battery": r["battery"], "qty": r["qty"],
            "price": plain(r["price"], r["currency"]), "price_label": fmt(r["price"], r["currency"]),
            "added_by": f"{r['added_by']} ({r['added_code']})", "added_at": r["added_at"]}


def listing(con, params, user):
    q = " ".join(str(params.get("q") or "").split())[:80]
    where, args = [], []
    if q:
        like = "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"
        where.append("(s.name LIKE ? ESCAPE '\\' OR s.imei LIKE ? ESCAPE '\\' OR s.serial LIKE ? ESCAPE '\\' OR s.supplier LIKE ? ESCAPE '\\' "
                     "OR s.name || ' ' || s.storage LIKE ? ESCAPE '\\')")
        args += [like] * 5
    show = params.get("show")
    if show != "all":
        where.append(f"{LEFT} {'<=' if show == 'gone' else '>'} 0")
    clause = " WHERE " + " AND ".join(where) if where else ""
    rows = con.execute(f"SELECT s.*, {LEFT} qty FROM stock s{clause} ORDER BY s.kind, s.name COLLATE NOCASE, s.id LIMIT 500", args).fetchall()
    currency = get_settings(con)["currency"]
    totals = {"device": 0, "item": 0}
    worth, models, suppliers = 0, {}, []
    for r in con.execute(f"SELECT name, storage, supplier, kind, price, currency, {LEFT} qty FROM stock s"):
        totals[r["kind"]] += r["qty"]
        if r["qty"] > 0:
            label = f"{r['name']}, {r['storage']}" if r["storage"] else r["name"]
            models.setdefault(label.casefold(), [label, 0])[1] += r["qty"]
        if r["supplier"] not in suppliers:
            suppliers.append(r["supplier"])
        worth += r["qty"] * r["price"] if r["currency"] == currency else 0
    return {"rows": [_row(r) for r in rows], "devices": totals["device"], "items": totals["item"], "models": sorted(models.values(), key=lambda m: m[0].casefold()), "suppliers": suppliers[-200:],
            **({"worth": fmt(worth, currency)} if user["role"] == "owner" else {})}


def available(con, currency):
    rows = con.execute(f"SELECT s.*, {LEFT} qty FROM stock s WHERE {LEFT} > 0 AND s.currency = ? ORDER BY s.name COLLATE NOCASE, s.id LIMIT 1000",
                       (currency,)).fetchall()
    return [{k: v for k, v in _row(r).items() if k not in ("supplier", "added_by", "added_at")} for r in rows]


def history(con, stock_id, user, problem):
    row = fetch(con, stock_id, problem)
    moves = con.execute("SELECT m.*, d.staff_id FROM stock_moves m LEFT JOIN documents d ON d.id = m.doc_id WHERE m.stock_id = ? ORDER BY m.id DESC", (stock_id,)).fetchall()
    return {**_row(row), "moves": [{"change": m["change"], "reason": m["reason"], "actor": f"{m['actor']} ({m['actor_code']})", "at": m["at"],
                                    "doc_id": m["doc_id"] if user["role"] == "owner" or m["staff_id"] == user["id"] else None} for m in moves]}
