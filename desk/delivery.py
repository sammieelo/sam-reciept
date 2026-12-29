"""Emails, webhooks and live in-app alerts.

Outgoing messages are saved in the same transaction as the document, then sent straight away by a
background thread. If the mail server or webhook is down, they are retried instead of lost.
"""
import asyncio
import html
import ipaddress
import json
import logging
import smtplib
import socket
import ssl
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from urllib.parse import urlsplit

from . import config, devices, push
from .db import get_settings, now, reading, writing
from .security import webhook_signature

log = logging.getLogger("desk.delivery")
RETRY_MINUTES = [1, 5, 15, 60, 240, 720]
_wake = threading.Event()
_stop = threading.Event()


# ------------------------------------------------------------ live in-app alerts

class Hub:
    def __init__(self):
        self.loop, self.queues = None, set()

    def subscribe(self):
        q = asyncio.Queue(maxsize=100)
        self.queues.add(q)
        return q

    def publish(self):
        if self.loop:
            self.loop.call_soon_threadsafe(self._push)

    def _push(self):
        for q in self.queues:
            if not q.full():
                q.put_nowait("new")


hub = Hub()


def nudge():
    """Call after a commit: sends queued messages now and tells open owner screens to refresh."""
    _wake.set()
    hub.publish()


# ------------------------------------------------------------ queueing

def email_ready():
    return bool(config.SMTP_HOST and config.SMTP_FROM)


def queue(con, kind, doc_id, target, payload):
    con.execute("INSERT INTO outbox (kind, doc_id, target, payload, next_at, created_at) VALUES (?,?,?,?,?,?)",
                (kind, doc_id, target, json.dumps(payload, ensure_ascii=False), now(), now()))


def queue_owner_alert(con, doc, event, actor, actor_code, reason=""):
    from .documents import NOUN, account_line, headline_amount, share_url
    from .money import fmt, plain
    settings = get_settings(con)
    snap = json.loads(doc["snapshot"])
    amount = fmt(headline_amount(doc), doc["currency"])
    named = devices.summary(snap)
    flag = snap.get("flag", "") if event == "issued" else ""
    body = {
        "event": f"{doc['type']}.{event}",
        "text": f"{NOUN[doc['type']]} {doc['number']} {event} by {actor} ({actor_code}) for {doc['customer_name']}, {amount}"
                + (f". {named}" if named else "")
                + (f". {flag}" if flag else "")
                + (f". Reason: {reason}" if reason else ""),
        "number": doc["number"], "type": doc["type"], "issuance_code": doc["iss_code"], "staff_name": actor,
        "issuer_code": actor_code, "customer": doc["customer_name"], "currency": doc["currency"],
        "amount": plain(headline_amount(doc), doc["currency"]), "amount_label": amount,
        "timestamp": doc["issued_at"] if event == "issued" else doc["void_at"],
        "time_label": snap["time_label"] if event == "issued" else "", "reason": reason,
        "payment": ", paid into ".join(v for v in (snap["method"], account_line(snap["account"]) if snap.get("account") else "") if v),
        "devices": named, "warning": flag, "verify_url": f"{config.BASE_URL}/v/{doc['iss_code']}",
    }
    con.execute("INSERT INTO notifications (doc_id, event, body, created_at) VALUES (?,?,?,?)",
                (doc["id"], event, json.dumps(body, ensure_ascii=False), now()))
    if settings["notify_email"] and settings["owner_email"]:
        queue(con, "owner_email", doc["id"], settings["owner_email"], body)
    if settings["webhook_url"]:
        queue(con, "webhook", doc["id"], settings["webhook_url"],
              {**body, "content": body["text"], "pdf_url": share_url(doc)})
    for sub in con.execute("SELECT * FROM push_subscriptions"):
        queue(con, "push", doc["id"], sub["endpoint"], {
            "title": f"{doc['number']} {event}, {amount}", "url": f"/#/doc/{doc['id']}", "tag": f"{doc['number']}-{event}",
            "body": "\n".join(v for v in (f"{actor} ({actor_code}) for {doc['customer_name']}", body["payment"], named,
                                          flag, reason, f"{doc['iss_code']}, {body['time_label']}".strip(", ")) if v)[:900]})


# ------------------------------------------------------------ sending

def _message(to, subject, business, intro, rows, link=None, reply_to="", attachment=None):
    msg = EmailMessage()
    msg["Subject"] = " ".join(subject.split())[:200]
    msg["From"] = formataddr((business or "Receipts", config.SMTP_FROM))
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain=config.SMTP_FROM.split("@")[-1] or "localhost")
    if reply_to:
        msg["Reply-To"] = reply_to
    text = intro + "\n\n" + "\n".join(f"{k}: {v}" for k, v in rows)
    if link:
        text += f"\n\n{link[0]}: {link[1]}"
    msg.set_content(text)
    e = html.escape
    cells = "".join(
        f'<tr><td style="padding:9px 14px;background:#e9edf0;border-bottom:4px solid #fff;color:#5c6166">{e(k)}</td>'
        f'<td style="padding:9px 14px;background:#e9edf0;border-bottom:4px solid #fff;text-align:right">{e(str(v))}</td></tr>'
        for k, v in rows)
    button = (f'<p style="margin:24px 0 0"><a href="{e(link[1])}" style="background:#3b5c73;color:#fff;padding:12px 20px;'
              f'text-decoration:none">{e(link[0])}</a></p>') if link else ""
    msg.add_alternative(
        f'<div style="font-family:Montserrat,Helvetica,Arial,sans-serif;font-size:15px;line-height:1.5;color:#26292c;max-width:520px">'
        f'<p>{e(intro)}</p><table style="width:100%;border-collapse:collapse;font-size:14px">{cells}</table>{button}</div>',
        subtype="html")
    if attachment:
        msg.add_attachment(attachment[1], maintype="application", subtype="pdf", filename=attachment[0])
    return msg


def send_message(msg):
    context = ssl.create_default_context()
    if config.SMTP_SECURITY == "ssl":
        server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=20, context=context)
    else:
        server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20)
    with server:
        if config.SMTP_SECURITY == "starttls":
            server.starttls(context=context)
        if config.SMTP_USER:
            server.login(config.SMTP_USER, config.SMTP_PASSWORD)
        server.send_message(msg)


def send_test(to, business):
    send_message(_message(to, "Email is working", business, "Your receipt system can send email from this address.",
                          [("Sent to", to)]))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def may_call(host, resolve=True):
    """False for this computer and private networks, so alerts cannot be pointed at things behind the firewall."""
    if config.ALLOW_LOCAL_WEBHOOK:
        return True
    try:
        found = [host.strip("[]")] if not resolve else [r[4][0] for r in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]
        return all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found)
    except ValueError:  # a name, not an address
        return "." in host and not host.lower().rstrip(".").endswith((".localhost", ".local", ".internal"))


def _send_push(endpoint, body):
    with reading() as con:
        sub = con.execute("SELECT * FROM push_subscriptions WHERE endpoint = ?", (endpoint,)).fetchone()
    if not sub:
        return
    try:
        with urllib.request.build_opener(NoRedirect).open(push.build_request(sub, body), timeout=15) as res:
            res.read(1000)
    except urllib.error.HTTPError as e:
        if e.code not in (404, 410):
            raise
        with writing() as con:  # the phone removed the app or turned alerts off
            con.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))


def _send(job):
    from .documents import NOUN, headline_amount, pdf_bytes, share_url
    from .money import fmt
    with reading() as con:
        doc = con.execute("SELECT * FROM documents WHERE id = ?", (job["doc_id"],)).fetchone()
        settings = get_settings(con)
        file = pdf_bytes(con, doc)
    body = json.loads(job["payload"])
    name = settings["business_name"]
    if job["kind"] == "webhook":
        if not may_call(urlsplit(job["target"]).hostname or ""):
            raise RuntimeError("The webhook address leads to a private network, so nothing was sent.")
        raw = json.dumps(body, ensure_ascii=False).encode()
        req = urllib.request.Request(job["target"], raw, {
            "Content-Type": "application/json", "User-Agent": "ReceiptDesk/1",
            "X-Desk-Signature": webhook_signature(raw), "X-Desk-Delivery": str(job["id"])})
        with urllib.request.build_opener(NoRedirect).open(req, timeout=15) as res:
            res.read(1000)
        return
    if job["kind"] == "push":
        _send_push(job["target"], body)
        return
    if not email_ready():
        raise RuntimeError("Email is not set up on the server yet.")
    attachment = (f"{doc['number']}.pdf", file)
    noun = NOUN[doc["type"]]
    if job["kind"] == "owner_email":
        rows = [("Document", doc["number"]), ("Staff", f"{body['staff_name']} ({body['issuer_code']})"),
                ("Customer", body["customer"])]
        rows += [("Device", body["devices"])] if body.get("devices") else []
        rows += [("Payment", body["payment"])] if body.get("payment") else []
        rows += [("Amount", body["amount_label"]), ("Verification code", doc["iss_code"])]
        rows += [("Check this", body["warning"])] if body.get("warning") else []
        rows += [("Issued", body["time_label"])] if body["time_label"] else []
        rows += [("Reason", body["reason"])] if body["reason"] else []
        msg = _message(job["target"], f"{doc['number']} {body['event'].split('.')[1]}: {body['amount_label']}, {body['staff_name']}", name,
                       f"{noun} {doc['number']} was {body['event'].split('.')[1]} by {body['staff_name']}.", rows,
                       ("Open the record", f"{config.BASE_URL}/#/doc/{doc['id']}"), attachment=attachment)
    else:
        snap = json.loads(doc["snapshot"])
        rows = [(f"{noun} number", doc["number"]), ("Date", snap["date_label"]),
                ("Amount", fmt(headline_amount(doc), doc["currency"]))]
        rows += [("Due", snap["due_label"])] if doc["type"] == "invoice" else []
        intro = {"invoice": f"Hello {doc['customer_name']}, your invoice from {name} is attached.",
                 "receipt": f"Hello {doc['customer_name']}, thank you for your payment. Your receipt is attached.",
                 "credit_note": f"Hello {doc['customer_name']}, your credit note from {name} is attached."}[doc["type"]]
        msg = _message(job["target"], f"{noun} {doc['number']} from {name}", name, intro, rows,
                       ("View the PDF online", share_url(doc)), settings["email"], attachment)
    send_message(msg)


def run_due():
    with reading() as con:
        jobs = con.execute("SELECT * FROM outbox WHERE status = 'queued' AND next_at <= ? ORDER BY id LIMIT 20",
                           (now(),)).fetchall()
    for job in jobs:
        error = None
        try:
            _send(job)
        except urllib.error.HTTPError as e:
            error = f"The {'push service' if job['kind'] == 'push' else 'webhook'} answered with status {e.code}."
        except Exception as e:  # any failure is recorded on the job and retried
            error = str(e)[:300] or type(e).__name__
            log.warning("Delivery %s (%s) failed: %s", job["id"], job["kind"], error)
        tries = job["attempts"] + 1
        with writing() as con:
            if error is None:
                con.execute("UPDATE outbox SET status='sent', attempts=?, sent_at=?, error=NULL WHERE id=?",
                            (tries, now(), job["id"]))
            elif tries > len(RETRY_MINUTES):
                con.execute("UPDATE outbox SET status='failed', attempts=?, error=? WHERE id=?", (tries, error, job["id"]))
            else:
                later = datetime.now(timezone.utc) + timedelta(minutes=RETRY_MINUTES[tries - 1])
                con.execute("UPDATE outbox SET attempts=?, error=?, next_at=? WHERE id=?",
                            (tries, error, later.isoformat(timespec="milliseconds"), job["id"]))
    return len(jobs)


def _worker():
    while not _stop.is_set():
        try:
            more = run_due()
        except Exception:
            log.exception("Delivery worker error")
            more = 0
        if not more:
            _wake.wait(20)
            _wake.clear()


def start():
    _stop.clear()
    threading.Thread(target=_worker, name="delivery", daemon=True).start()


def stop():
    _stop.set()
    _wake.set()
