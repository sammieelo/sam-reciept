"""Print-ready A4 documents.

Every document uses the sidebar layout: tinted column with the logo, spacious right column.
The earlier full-width layout is kept only to redraw documents that were issued with it, for example when one is voided.
Everything is drawn from the document's own snapshot, so later settings changes never alter it.
"""
import io
from functools import lru_cache

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from .config import ROOT
from .money import fmt

W, H = A4
INK, SOFT, PAPER, ROW, WHITE = "#26292C", "#5C6166", "#F2F1EF", "#E3E2E1", "#FFFFFF"
SIDE, RULE = "#EAE6E2", "#ABA7A3"
FONTS = {"light": "Light", "regular": "Regular", "semi": "SemiBold", "bold": "Bold"}
for _key, _file in FONTS.items():
    pdfmetrics.registerFont(TTFont(f"M-{_key}", str(ROOT / "desk" / "fonts" / f"Montserrat-{_file}.ttf")))

TITLES = {"invoice": "INVOICE", "receipt": "RECEIPT", "credit_note": "CREDIT NOTE"}


@lru_cache(1)
def _glyphs():
    return set(pdfmetrics.getFont("M-regular").face.charToGlyph)


def unprintable(text):
    """Characters the document font has no shape for (they would print as empty boxes)."""
    return sorted({c for c in text if c not in "\n\t" and ord(c) not in _glyphs()})


class Sheet:
    """Thin top-down wrapper around a reportlab canvas."""

    def __init__(self, buffer, doc, pages):
        self.c = Canvas(buffer, pagesize=A4, pageCompression=1, invariant=1)
        self.doc, self.pages, self.page = doc, pages, 1
        self.c.setTitle(f"{TITLES[doc['type']].title()} {doc['number']}")
        self.c.setAuthor(doc["business"]["business_name"])
        self.c.setSubject(doc["iss_code"])

    def rect(self, x, y, w, h, color):
        self.c.setFillColor(HexColor(color))
        self.c.rect(x, H - y - h, w, h, stroke=0, fill=1)

    def line(self, x1, y, x2, color=INK, width=0.6):
        self.c.setStrokeColor(HexColor(color))
        self.c.setLineWidth(width)
        self.c.line(x1, H - y, x2, H - y)

    def width(self, s, font, size, space=0):
        return pdfmetrics.stringWidth(s, f"M-{font}", size) + space * max(len(s) - 1, 0)

    def text(self, x, y, s, size=9.5, font="regular", color=INK, align="left", space=0, fit=None):
        s = str(s)
        while fit and size > 5 and self.width(s, font, size, space) > fit:
            size -= 0.25
        w = self.width(s, font, size, space)
        if align == "right":
            x -= w
        elif align == "center":
            x -= w / 2
        t = self.c.beginText(x, H - y)
        t.setFont(f"M-{font}", size)
        t.setFillColor(HexColor(color))
        t.setCharSpace(space)
        t.textOut(s)
        self.c.drawText(t)
        return size

    def wrap(self, s, w, size=9.5, font="regular"):
        lines = []
        for para in str(s).split("\n"):
            line = ""
            for word in para.split():
                while self.width(word, font, size) > w:  # unbroken strings such as long emails
                    cut = len(word)
                    room = w - (self.width(line + " ", font, size) if line else 0)
                    while cut > 1 and self.width(word[:cut], font, size) > room:
                        cut -= 1
                    if line and self.width(word[:cut], font, size) > room:
                        lines.append(line)
                        line = ""
                        continue
                    lines.append((line + " " + word[:cut]).strip())
                    line, word = "", word[cut:]
                trial = f"{line} {word}".strip()
                if self.width(trial, font, size) <= w:
                    line = trial
                else:
                    lines.append(line)
                    line = word
            if line:
                lines.append(line)
        return lines

    def block(self, x, y, lines, w, size=9.5, lead=13.5, color=INK):
        for entry in lines:
            # Shrink a long email or web address slightly rather than splitting it.
            longest = max((self.width(word, "regular", size) for word in str(entry).split()), default=0)
            fitted = max(size * min(1, w / longest), size * 0.75) if longest else size
            for ln in self.wrap(entry, w + 0.01, fitted):
                self.text(x, y, ln, fitted, color=color)
                y += lead
        return y

    def qr(self, x, y, side, data):
        self.rect(x, y, side, side, WHITE)  # scanners need a clear white margin
        x, y, side = x + 4, y + 4, side - 8
        widget = QrCodeWidget(data, barLevel="M", barBorder=0)
        x1, y1, x2, y2 = widget.getBounds()
        d = Drawing(side, side, transform=[side / (x2 - x1), 0, 0, side / (y2 - y1), 0, 0])
        d.add(widget)
        renderPDF.draw(d, self.c, x, H - y - side)

    def logo(self, data, x, y, w, h, align="center"):
        """Fits the logo inside the box. Returns False when there is none."""
        if not data:
            return False
        img = ImageReader(io.BytesIO(data))
        iw, ih = img.getSize()
        k = min(w / iw, h / ih)
        iw, ih = iw * k, ih * k
        dx = {"left": 0, "center": (w - iw) / 2, "right": w - iw}[align]
        self.c.drawImage(img, x + dx, H - y - (h + ih) / 2, iw, ih, mask="auto")
        return True

    def stamp(self, word, sub=""):
        c = self.c
        c.saveState()
        c.translate(W / 2, H / 2)
        c.rotate(35)
        c.setFillColor(HexColor("#B3362B" if word == "VOID" else "#4E6577"))
        original = word == "ORIGINAL COPY"  # on every issued document, so kept faint enough to read through
        c.setFillAlpha(0.09 if original else 0.2)
        size = 150 if word == "VOID" else 72 if original else 96
        c.setFont("M-bold", size)
        c.drawCentredString(0, -size / 3, word)
        if sub:
            c.setFillAlpha(0.75)
            c.setFont("M-semi", 11)
            for i, ln in enumerate(self.wrap(sub, 420, 11, "semi")[:3]):
                c.drawCentredString(0, -size / 3 - 22 - i * 15, ln)
        c.restoreState()

    def finish_page(self, stamp):
        if stamp:
            self.stamp(*stamp)
        self.c.showPage()
        self.page += 1


def _meta(doc):
    noun = {"invoice": "Invoice", "receipt": "Receipt", "credit_note": "Credit note"}[doc["type"]]
    rows = [(f"{noun} number", doc["number"]), ("Date", doc["date_label"])]
    if doc["type"] == "invoice" and doc.get("due_label"):
        rows.append(("Due date", doc["due_label"]))
    if doc.get("parent_number"):
        rows.append(("For" if doc["type"] == "credit_note" else "Invoice", doc["parent_number"]))
    return rows


def _item_lines(s, item, name_w, full_w, size, small=7.6):
    """The item name, then the device record in small type beneath it."""
    names = s.wrap(item["description"], name_w, size)
    d, info = item.get("device"), []
    if item.get("phone"):  # an invoice says only new or used
        info += s.wrap("New phone" if item["phone"]["tier"] == "new" else "Used phone", full_w, small)
    if d:
        ids = [f"IMEI: {d['imei']}"] if d["imei"] else []
        ids += [f"Serial number: {d['serial']}"] if d["serial"] else []
        tier = "Brand-new" if d["tier"] == "new" else "Used"
        battery = []
        if d["tier"] == "used" and "battery" in d:
            battery = [f"Battery health: {d['battery']}%" if d["battery"] else "Battery health: not recorded"]
        for row in (", ".join(ids), *battery, f"Condition: {d['condition']}",
                    f"{tier} device, purchased {d['purchase_label']}. Warranty valid to {d['warranty_label']}."):
            info += s.wrap(row, full_w, small)
    return names, info


def _terms(s, doc, x, y, w, columns, draw=True, size=6.9):
    """Warranty terms in small type. Returns the height used."""
    pairs = doc.get("warranty") or []
    if not pairs:
        return 0
    lead, gap = size * 1.28, 18
    cw = (w - gap * (columns - 1)) / columns
    blocks = [(head, s.wrap(text, cw, size)) for head, text in pairs]
    heights = [lead * (len(lines) + bool(head)) + 4 for head, lines in blocks]
    split = len(blocks)
    if columns == 2:  # the split that leaves the columns closest in height
        split = min(range(1, len(blocks) + 1), key=lambda i: max(sum(heights[:i]), sum(heights[i:])))
    parts = [(blocks[:split], 0), (blocks[split:], cw + gap)]
    tall = max(sum(heights[:split]), sum(heights[split:]))
    if draw:
        s.text(x, y, "WARRANTY TERMS", 8, "semi", space=0.5)
        for group, dx in parts:
            yy = y + 13
            for head, lines in group:
                if head:
                    s.text(x + dx, yy, head, size, "semi")
                    yy += lead
                for ln in lines:
                    s.text(x + dx, yy, ln, size, color=SOFT)
                    yy += lead
                yy += 4
    return tall + 13


def _signature(s, doc, image, x, y, w):
    """Signature line, with the captured signature on it when there is one. y is the line itself."""
    if doc["type"] != "receipt" and not image:  # only receipts are signed; some older invoices were too
        return
    if image:
        s.logo(image, x + 6, y - 38, w - 12, 36, "left")
    s.line(x, y, x + w, SOFT, 0.7)
    s.text(x, y + 10, f"Customer signature: {doc['customer']['name']}", 7.6, fit=w)
    s.text(x, y + 20, f"Signed on {doc['time_label']}. Details and terms accepted." if image else "Sign here to accept the details and terms",
           6.6, color=SOFT, fit=w)


def _customer(doc):
    c = doc["customer"]
    return [v for v in (c["name"], c["address"], c["phone"], c["email"]) if v]


def _payment(doc):
    """(heading, lines): bank details on an invoice, what was received on a receipt."""
    b = doc["business"]
    if doc["type"] == "receipt":
        lines = [f"Paid by: {doc['method']}"]
        if doc.get("reference"):
            lines.append(f"Reference: {doc['reference']}")
        return "PAYMENT RECEIVED", lines
    if doc["type"] == "credit_note":
        return "REASON FOR CREDIT", [doc["reason"]]
    lines = []
    if b.get("account_number"):
        lines += [f"Bank: {b['bank_name']}", f"Account name: {b['account_name'] or b['business_name']}",
                  f"Account number: {b['account_number']}"]
    if b["payment_other"]:
        lines.append(b["payment_other"])
    return "PAYMENT METHODS", lines


def _totals(doc):
    """(plain rows, highlighted row, rows after it)"""
    cur = doc["currency"]
    rows = [("Subtotal", doc["subtotal"])]
    if doc["tax"] or float(doc["tax_rate"]):
        rows.append((f"{doc['tax_label']} ({doc['tax_rate']}%)", doc["tax"]))
    after = []
    if doc["type"] == "receipt":
        partial = doc["amount_paid"] != doc["total"]
        if partial:
            rows.append(("Total", doc["total"]))
        if doc.get("credited"):
            rows.append(("Credited", -doc["credited"]))
        if doc.get("previously_paid"):
            rows.append(("Paid earlier", -doc["previously_paid"]))
        if partial:
            after.append(("Balance due", doc["balance"]))
        main = ("PAID", doc["amount_paid"])
    else:
        main = ({"invoice": "TOTAL DUE", "credit_note": "CREDITED"}[doc["type"]], doc["total"])
    f = lambda pairs: [(k, fmt(v, cur)) for k, v in pairs]
    return f(rows), f([main])[0], f(after)


def _tint_row(accent):
    c = HexColor(accent)
    lum = 0.2126 * c.red ** 2.2 + 0.7152 * c.green ** 2.2 + 0.0722 * c.blue ** 2.2
    return WHITE if lum < 0.5 else INK


# ---------------------------------------------------------------- Earlier full-width layout

def _layout_a(s, doc, logo, stamp, sign):
    b, accent = doc["business"], doc["business"]["accent"]
    on_accent = _tint_row(accent)
    left, right, foot = 47, 548, 50
    heading, pay_lines = _payment(doc)
    rows, main, after = _totals(doc)

    def background():
        if b["paper_tint"]:
            s.rect(0, 0, W, H, PAPER)
        s.rect(0, H - foot, W, foot, accent)
        contacts = [v for v in (b["phone"], b["email"], b["website"]) if v]
        for i, v in enumerate(contacts):
            s.text(W * (i + 1) / (len(contacts) + 1), H - foot / 2 + 3, v, 8.5, color=INK, align="center", fit=165)
        if s.pages > 1:
            s.text(right, H - foot - 10, f"{doc['number']}, page {s.page} of {s.pages}", 7.5, color=SOFT, align="right")

    def table_head(y):
        s.rect(left, y, right - left, 28, accent)
        for x, label, al in ((left + 16, "DESCRIPTION", "left"), (345, "QTY", "center"),
                             (440, "PRICE", "right"), (right - 16, "TOTAL", "right")):
            s.text(x, y + 17.5, label, 9, "bold", on_accent, al, 0.6)
        return y + 35

    background()
    s.text(left + 8, 76, TITLES[doc["type"]], 47 if doc["type"] != "credit_note" else 40, "light", accent, space=1)
    s.logo(logo, right - 150, 36, 150, 52, "right")
    y = 103
    for k, v in _meta(doc):
        s.text(left + 10, y, f"{k}: {v}", 9)
        y += 13
    y = max(y + 14, 156)
    s.text(left + 10, y, "BILL TO:", 9.5, "bold")
    s.text(355, y, "FROM:", 9.5, "bold")
    y1 = s.block(left + 10, y + 17, _customer(doc), 255, 9.5)
    origin = [b["business_name"], b["address"], f"Tax ID: {b['tax_id']}" if b["tax_id"] else ""]
    y2 = s.block(355, y + 17, [v for v in origin if v], right - 355, 9.5)
    y = table_head(max(y1, y2) + 14)

    gap = 8 if len(doc["items"]) <= 3 else 4
    for item in doc["items"]:
        lines, info = _item_lines(s, item, 255, right - left - 32, 9)
        h = max(29, 17 + 12 * len(lines)) + (10.5 * len(info) + 2 if info else 0)
        if y + h > H - foot - 24:
            s.finish_page(stamp)
            background()
            y = table_head(44)
        s.rect(left, y, right - left, h, ROW)
        mid = y + (h / 2 if not info else 8.5 + 6 * len(lines)) + 3.2
        for i, ln in enumerate(lines):
            s.text(left + 16, mid - (len(lines) - 1) * 6 + i * 12, ln, 9, "semi" if info else "regular")
        for i, ln in enumerate(info):
            s.text(left + 16, mid + (len(lines) - 1) * 6 + 13 + i * 10.5, ln, 7.6, color=SOFT)
        s.text(345, mid, item["qty"], 9, align="center", fit=50)
        s.text(440, mid, fmt(item["price"], doc["currency"]), 9, align="right", fit=72)
        s.text(right - 16, mid, fmt(item["total"], doc["currency"]), 9, align="right", fit=84)
        y += h + gap

    # Closing block: payment and totals, then who issued it, then thanks.
    pay_h = 18 + 12.5 * sum(len(s.wrap(v, 235, 8.5)) for v in pay_lines)
    note = s.wrap(doc["note"], 235, 8.5) if doc.get("note") else []
    terms = s.wrap(b["terms"], 235, 8.5) if doc["type"] == "invoice" and b["terms"] else []
    note_h = sum(20 + 12 * len(x) for x in (note, terms) if x)
    sum_h = 24 * (len(rows) + len(after)) + 27
    block_h = max(pay_h + note_h, sum_h)
    base = H - foot - 94
    for size in (8.2, 7.5, 6.9):  # as large as the page allows
        terms_h = _terms(s, doc, left, 0, right - left, 2, False, size)
        if y + 10 + block_h + 16 + terms_h <= base:
            break
    if y + 10 + block_h + 16 + terms_h > base:
        s.finish_page(stamp)
        background()
        y = 44
    y += 10

    yy = y + 12
    if pay_lines:
        s.text(left, yy, heading, 9.5, "semi")
        yy = s.block(left, yy + 16, pay_lines, 235, 8.5, 12.5)
    for title, lines in (("TERMS", terms), ("NOTE", note)):
        if lines:
            s.text(left, yy + 7, title, 8, "semi")
            yy = s.block(left, yy + 20, lines, 235, 8.5, 12)

    ty, sx = y, 330
    def total_row(k, v, strong=False):
        nonlocal ty
        h = 23 if strong else 20
        s.rect(sx, ty, right - sx, h, accent if strong else ROW)
        s.text(sx + 88, ty + h / 2 + 3.2, k.upper(), 9 if strong else 8, "bold" if strong else "regular",
               INK, "right", fit=82)
        s.text(right - 14, ty + h / 2 + 3.4, v, 10.5 if strong else 9.5, "semi" if strong else "regular",
               INK, "right", fit=108)
        ty += h + 4
    for k, v in rows:
        total_row(k, v)
    total_row(*main, strong=True)
    for k, v in after:
        total_row(k, v)

    _terms(s, doc, left, base - terms_h + 2, right - left, 2, True, size)
    s.qr(left, base + 3, 58, doc["verify_url"])
    _issued_by(s, doc, left + 68, base + 16, 208)
    _signature(s, doc, sign, 340, base + 40, right - 340)
    s.text(W / 2, H - foot - 13, b["thank_you"].upper(), 15, "light", accent, "center", 0.6, fit=300)


def _issued_by(s, doc, x, y, w):
    s.text(x, y, doc["iss_code"], 8.5, "semi", fit=w)
    s.text(x, y + 13, f"Issued by {doc['issuer']['name']} ({doc['issuer']['code']})", 8, color=SOFT, fit=w)
    s.text(x, y + 25, doc["time_label"], 8, color=SOFT, fit=w)
    s.text(x, y + 37, "Scan to check this document is genuine", 8, color=SOFT, fit=w)


# ---------------------------------------------------------------- Sidebar layout

def _layout_b(s, doc, logo, stamp, sign, tight=0):
    """tight runs from 0, the roomy reference spacing, to 1, the closest spacing that still reads well."""
    fit = lambda roomy, close: roomy + (close - roomy) * tight
    b, sw = doc["business"], 178
    x0, x1, sx = 203, 549, 35
    inner = sw - sx - 14
    rows, main, after = _totals(doc)
    qty_x, rate_x = 372, 455

    def label(x, y, t, align="left"):
        s.text(x, y, t, 8.6, "semi", align=align, space=1.1)

    def sidebar(full):
        s.rect(0, 0, sw, H, SIDE)
        if s.pages > 1:
            s.text(x1, H - 24, f"{doc['number']}, page {s.page} of {s.pages}", 7.5, color=SOFT, align="right")
        name = b["business_name"]
        if not s.logo(logo, 32, 70, sw - 64, 66):
            c = s.c
            c.setStrokeColor(HexColor(INK))
            c.setLineWidth(1.2)
            c.circle(sw / 2, H - 105, 27, stroke=1, fill=0)
            s.text(sw / 2, 115.5, name[:1].upper(), 30, "regular", align="center")
        lines, size = [name.upper()], 14
        if s.width(name.upper(), "regular", 14, 2.5) > sw - 40:
            size = 11
            lines = s.wrap(name.upper(), (sw - 40) * 0.82, 11)[:3]
        for i, ln in enumerate(lines):
            s.text(sw / 2, 160 + i * 16, ln, size, align="center", space=2.5 if size == 14 else 1.4, fit=sw - 30)
        if not full:
            return
        # Only the registration numbers sit under the name; the shop's details are the "Pay to" block.
        top = 160 + (len(lines) - 1) * 16 + 19
        for v in (f"CAC Reg. No: {b['cac_number']}" if b.get("cac_number") else "", f"Tax ID: {b['tax_id']}" if b["tax_id"] else ""):
            if v:
                s.text(sw / 2, top, v, 8, color=SOFT, align="center", fit=sw - 24)
                top += 11.5
        account = doc.get("account")
        if "account" not in doc and b.get("account_number"):  # issued before bank details were entered per sale
            account = {"bank": b["bank_name"], "number": b["account_number"], "name": b["account_name"] or name}
        bank = [account["bank"], account["name"], account["number"]] if account else []
        if doc["type"] == "credit_note":
            details = _payment(doc)
        elif doc["type"] == "invoice":
            details = ("PAYMENT DETAILS", bank + ([b["payment_other"]] if b["payment_other"] else []))
        else:
            how = [] if doc["method"] == "Bank transfer" and bank else [doc["method"]]
            details = ("PAYMENT DETAILS", how + bank + ([f"Ref: {doc['reference']}"] if doc["reference"] else []))
        sections = [("FROM" if doc["type"] == "credit_note" else "PAY TO",
                     [v for v in (name, b["address"], b["phone"], b["email"], b["website"]) if v]), details,
                    ("TERMS", [b["terms"]] if doc["type"] == "invoice" and b["terms"] else []),
                    ("NOTE", [doc["note"]] if doc.get("note") else [])]
        sections = [(title, body) for title, body in sections if body]
        # Everything must fit between the logo and the verification block: start higher first, then use smaller type.
        for size, lead in ((9.3, 14.5), (8.4, 12.5), (7.6, 11), (6.6, 9)):
            tall = sum(44 + lead * sum(len(s.wrap(v, inner, size)) for v in body) for _, body in sections) - 24
            y = min(352, H - 142 - tall)
            if y >= top + 18:
                break
        y = max(y, top + 18)
        for title, body in sections:
            label(sx, y, title + ":")
            y = s.block(sx, y + 20, body, inner, size, lead) + 24
        s.qr(sx, H - 126, 56, doc["verify_url"])
        s.text(sx, H - 57, doc["iss_code"], 7.6, "semi", fit=sw - sx - 8)
        s.text(sx, H - 46, f"Issued by {doc['issuer']['name']} ({doc['issuer']['code']})", 7, color=SOFT, fit=sw - sx - 8)
        s.text(sx, H - 35.5, doc["time_label"], 7, color=SOFT, fit=sw - sx - 8)
        s.text(sx, H - 25, "Scan to check it is genuine", 7, color=SOFT)

    def table_head(y):
        label(x0 + 8, y, "DESCRIPTION")
        label(qty_x, y, "QTY", "center")
        label(rate_x, y, "RATE", "right")
        label(x1 - 6, y, "AMOUNT", "right")
        s.line(x0, y + 20, x1, INK, 1.3)
        return y + 20

    sidebar(True)
    s.text(x1 - 13, fit(111, 84), TITLES[doc["type"]], 40, "light", align="right", space=9, fit=x1 - x0 - 20)
    y = fit(163, 116)
    for k, v in _meta(doc):
        label(357, y, k.upper().replace("NUMBER", "NO.") + ":")
        s.text(x1 - 13, y, v, 10, align="right", fit=95)
        y += fit(18, 14)
    y = max(fit(255, 0), y + fit(22, 14))
    label(x0 + 13, y, "BILLED TO:")
    y = s.block(x0 + 13, y + fit(22, 16), _customer(doc), 300, fit(10.5, 9.3), fit(17, 12.5))
    y = table_head(max(fit(352, 0), y + fit(22, 12)))

    pad, small, step = fit(24 if len(doc["items"]) <= 3 else 15, 9), fit(7.6, 7), fit(10.5, 9.2)
    for i, item in enumerate(doc["items"]):
        lines, info = _item_lines(s, item, 138, x1 - x0 - 14, 9.3, small)
        h = pad + 11.5 * len(lines) + step * len(info)
        if y + h > H - 50:
            s.line(x0, y, x1, INK, 1.3)
            s.finish_page(stamp)
            sidebar(False)
            y = table_head(80)
        elif i:
            s.line(x0, y, x1, RULE, 0.6)
        mid = y + (pad + 11.5 * len(lines)) / 2 + (0 if not info else -2) + 3.3
        for j, ln in enumerate(lines):
            s.text(x0 + 8, mid - (len(lines) - 1) * 5.75 + j * 11.5, ln, 9.3, "semi" if info else "regular")
        for j, ln in enumerate(info):
            s.text(x0 + 8, mid + (len(lines) - 1) * 5.75 + fit(12.5, 11) + j * step, ln, small, color=SOFT)
        s.text(qty_x, mid, item["qty"], 9.3, align="center", fit=38)
        s.text(rate_x, mid, fmt(item["price"], doc["currency"]), 9.3, align="right", fit=62)
        s.text(x1 - 6, mid, fmt(item["total"], doc["currency"]), 9.3, align="right", fit=82)
        y += h
    s.line(x0, y, x1, INK, 1.3)

    base = H - fit(92, 80)  # where the terms end and the signature begins
    row, box = fit(18, 13.5), fit(52, 36)
    need = fit(20, 14) + row * len(rows) + (row + 2) * len(after) + box + fit(14, 12)
    for size in (8.2, 7.5, 6.9, 6.5):
        terms_h = _terms(s, doc, x0, 0, x1 - x0, 2, False, size)
        if y + need + terms_h <= base:
            break
    if y + need + terms_h > base:
        s.finish_page(stamp)
        sidebar(False)
        y = 60
    y += fit(20, 14)
    for k, v in rows:
        s.text(386, y, k, 9.5, fit=80)
        s.text(x1 - 6, y, v, 9.5, align="right", fit=95)
        y += row
    s.rect(x0, y - fit(2, 6), x1 - x0, box, SIDE)
    s.text(x0 + 21, y - fit(2, 6) + box / 2 + 4, main[0], 12, space=2.4)
    s.text(x1 - 22, y - fit(2, 6) + box / 2 + fit(7.5, 7), main[1], fit(23, 20), "semi", align="right", fit=185)
    y += box + fit(16, 9)
    for k, v in after:
        s.text(386, y, k, 9.5, "semi")
        s.text(x1 - 6, y, v, 9.5, "semi", align="right", fit=95)
        y += row + 2
    _terms(s, doc, x0, base - terms_h + 2, x1 - x0, 2, True, size)
    _signature(s, doc, sign, x0, base + fit(42, 40), 200)
    s.text(x1 - 6, base + fit(42, 40), b["thank_you"].upper(), 9, align="right", space=1.8, fit=130)


def render(doc, logo=None, stamp=None, sign=None):
    """stamp: None, ("PREVIEW",), ("ORIGINAL COPY",) or ("VOID", "reason")"""
    def drawn(pages, **spacing):
        buffer = io.BytesIO()
        sheet = Sheet(buffer, doc, pages)
        (_layout_b if doc["layout"] == "B" else _layout_a)(sheet, doc, logo, stamp, sign, **spacing)
        sheet.finish_page(stamp)
        return sheet, buffer

    # One page if at all possible: close the spacing up step by step, and only then use a second page.
    for tight in (0, 0.25, 0.5, 0.75, 1) if doc["layout"] == "B" else ():
        sheet, buffer = drawn(1, tight=tight)
        if sheet.page == 2:  # finishing the last page moves the counter on by one
            break
    else:
        sheet, _ = drawn(1)
        sheet, buffer = drawn(sheet.page - 1)
    sheet.c.save()
    return buffer.getvalue()
