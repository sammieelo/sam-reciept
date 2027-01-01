"""End-to-end tests against a real server, mail server and webhook. Run: python -m unittest discover tests"""
import http.cookiejar
import http.server
import json
import os
import re
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import struct
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
import zlib
from datetime import date
from email import message_from_bytes, policy
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["DATA_DIR"] = tempfile.mkdtemp()  # for the modules imported by these tests
MAIL, HOOKS = [], []


class FakeSMTP(socketserver.StreamRequestHandler):
    def handle(self):
        say = lambda s: self.wfile.write(s.encode() + b"\r\n")
        say("220 test")
        while line := self.rfile.readline():
            verb = line[:4].upper()
            if verb == b"DATA":
                say("354 go")
                body = b""
                while (part := self.rfile.readline()) != b".\r\n":
                    body += part[1:] if part.startswith(b"..") else part
                MAIL.append(message_from_bytes(body, policy=policy.default))
                say("250 ok")
            elif verb == b"QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")


class FakeHook(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        HOOKS.append((self.headers["X-Desk-Signature"], raw))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


class Client:
    def __init__(self, base):
        self.base = base
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, path, data=None, headers=None):
        h = {"x-desk": "1", "content-type": "application/json"} if data is not None else {}
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, json.dumps(data).encode() if data is not None else None, h)
        try:
            with self.http.open(req, timeout=20) as r:
                return r.status, self._body(r)
        except urllib.error.HTTPError as e:
            return e.code, self._body(e)

    @staticmethod
    def _body(r):
        raw = r.read()
        return json.loads(raw) if "json" in r.headers.get("content-type", "") else raw


def wait(check, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        if found := check():
            return found
        time.sleep(0.05)
    raise AssertionError("Timed out")


def sale(kind="receipt", **extra):
    return {"type": kind, "request_id": str(uuid.uuid4()),
            "customer": {"name": "Laura Bennett", "email": "laura@example.com", "phone": "0801 234 5678", "address": "12 Marina Road"},
            "items": [{"description": "Design work", "qty": "1.5", "price": "1000.33"},
                      {"description": "Prints", "qty": "3", "price": "250"}], **extra}


def png(ink=True, w=300, h=90):
    """A hand-made transparent PNG with a dark bar across it, standing in for a drawn signature."""
    rows = b"".join(b"\0" + b"".join(b"\x18\x22\x30\xff" if ink and 40 < y < 50 and 20 < x < 280 else b"\0\0\0\0" for x in range(w)) for y in range(h))
    chunk = lambda k, d: struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d))
    raw = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    import base64
    return "data:image/png;base64," + base64.b64encode(raw).decode()


_serials = iter(range(1, 10 ** 6))


def new_imei():
    body = f"49015420{next(_serials):06d}"
    total = sum(n - 9 if (n := int(c) * (2 if i % 2 else 1)) > 9 else n for i, c in enumerate(body))
    return body + str(-total % 10)


def phone(kind="receipt", device=None, **extra):
    d = {"model": "iPhone 11", "serial": "", "imei": new_imei(), "tier": "used", "condition": "Light scratches", **(device or {})}
    return sale(kind, items=[{"price": "150,000", "device": d}], **{"signature": png(), **extra})


class AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        socketserver.ThreadingTCPServer.daemon_threads = True
        smtp = serve(socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeSMTP))
        cls.hook = serve(http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHook))
        with socketserver.TCPServer(("127.0.0.1", 0), None) as s:
            port = s.server_address[1]
        cls.base = f"http://127.0.0.1:{port}"
        cls.env = {**os.environ, "DATA_DIR": cls.tmp.name, "PORT": str(port), "HOST": "127.0.0.1", "BASE_URL": cls.base,
                   "SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(smtp), "SMTP_SECURITY": "none", "SMTP_FROM": "desk@example.com",
                   "SMTP_USER": "", "no_proxy": "127.0.0.1", "PYTHONUNBUFFERED": "1", "TRUST_PROXY": "1",
                   "RATE_SCALE": "50", "ALLOW_LOCAL_WEBHOOK": "1"}
        cls.proc = subprocess.Popen([sys.executable, "run.py"], cwd=ROOT, env=cls.env, stdout=subprocess.DEVNULL)
        cls.owner = Client(cls.base)

        def up():
            try:
                return cls.owner.call("/healthz")[0] == 200
            except OSError:
                return False
        wait(up, 20)
        key = (Path(cls.tmp.name) / "setup.key").read_text()
        good = {"key": key, "owner_name": "Owner One", "passcode": "long-passcode",
                "currency": "NGN", "timezone": "Africa/Lagos", "owner_email": "owner@example.com", "tax_rate": "7.5"}
        assert cls.owner.call("/api/setup", {**good, "key": "wrong"})[0] == 403
        status, body = cls.owner.call("/api/setup", good)
        assert status == 200, body
        cls.owner_code = body["login_code"]
        assert cls.owner.call("/api/setup", good)[0] in (403, 409)
        cls.ada, cls.ada_id, cls.ada_code = cls.hire("Ada Obi", "ST-01", "2468")
        cls.ben, cls.ben_id, cls.ben_code = cls.hire("Ben Musa", "ST-02", "")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(10)
        cls.tmp.cleanup()

    @classmethod
    def hire(cls, name, issuer, pin):
        status, body = cls.owner.call("/api/staff", {"name": name, "issuer_code": issuer, "pin": pin})
        assert status == 200, body
        c = Client(cls.base)
        assert c.call("/api/login", {"code": body["login_code"].lower(), "pin": pin})[0] == 200
        return c, body["id"], body["login_code"]

    def db(self):
        return sqlite3.connect(Path(self.tmp.name) / "desk.db", isolation_level=None)

    def issue(self, who, *a, **k):
        status, body = who.call("/api/documents", sale(*a, **k))
        self.assertEqual(status, 200, body)
        return body

    def test_numbers_codes_and_totals(self):
        a, b = self.issue(self.ada), self.issue(self.ada)
        self.assertEqual(int(b["number"][7:]), int(a["number"][7:]) + 1)
        self.assertRegex(a["number"], r"^ST-RCT-\d{6}$")
        self.assertRegex(a["iss_code"], r"^ISS-ST01-\d{8}-[0-9A-F]{6}$")
        # 1.5 x 1000.33 = 1500.495 -> 1500.50; + 750 = 2250.50; 7.5% = 168.79
        self.assertEqual((a["total"], a["tax"]), ("₦2,419.29", "₦168.79"))
        self.assertIn("WAT (UTC+01:00)", a["time"])
        self.assertRegex(self.issue(self.ben, "invoice")["number"], r"^ST-INV-\d{6}$")

    def test_double_tap_issues_once(self):
        body = sale()
        results = []
        ts = [threading.Thread(target=lambda: results.append(self.ada.call("/api/documents", body))) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual({r[0] for r in results}, {200})
        self.assertEqual(len({r[1]["number"] for r in results}), 1)

    def test_parallel_issuing_has_no_gaps_or_repeats(self):
        got = []
        ts = [threading.Thread(target=lambda w=w: got.append(self.issue(w)["number"])) for w in [self.ada, self.ben] * 8]
        [t.start() for t in ts]
        [t.join() for t in ts]
        nums = sorted(int(n[7:]) for n in got)
        self.assertEqual(nums, list(range(nums[0], nums[0] + 16)))

    def test_staff_only_see_their_own(self):
        doc = self.issue(self.ada)
        self.assertEqual(self.ben.call(f"/api/documents/{doc['id']}")[0], 404)
        self.assertEqual(self.ben.call(f"/api/documents/{doc['id']}/pdf")[0], 404)
        self.assertEqual(self.ben.call(f"/api/documents/{doc['id']}/email", {"to": "x@example.com"})[0], 404)
        self.assertEqual(self.ben.call(f"/api/documents?q={doc['number']}&staff={self.ada_id}")[1]["count"], 0)
        self.assertEqual(self.owner.call(f"/api/documents/{doc['id']}")[0], 200)

    def test_owner_only_routes(self):
        for path in ("/api/overview", "/api/audit", "/api/staff", "/api/settings", "/api/notifications", "/api/export.csv", "/api/events"):
            self.assertEqual(self.ada.call(path)[0], 403, path)
        for path in ("/api/staff", f"/api/staff/{self.ben_id}", f"/api/staff/{self.ben_id}/code", "/api/settings",
                     "/api/settings/logo", "/api/integrity", "/api/documents/1/credit"):
            self.assertEqual(self.ada.call(path, {})[0], 403, path)
        anon = Client(self.base)
        for path in ("/api/documents", "/api/form", "/api/documents/1/pdf"):
            self.assertEqual(anon.call(path)[0], 401, path)

    def test_cross_site_requests_are_blocked(self):
        self.assertEqual(self.ada.call("/api/documents", sale(), {"x-desk": "0"})[0], 403)
        self.assertEqual(self.ada.call("/api/documents", sale(), {"content-type": "text/plain"})[0], 403)

    def test_codes_are_hashed_and_wrong_pins_lock(self):
        dump = "\n".join(self.db().iterdump())
        for code in (self.owner_code, self.ada_code, self.ben_code):
            self.assertNotIn(code, dump)
            self.assertNotIn(code.replace("-", ""), dump)
        self.assertNotIn("long-passcode", dump)
        _, _, code = self.hire("Lock Test", "ST-77", "1357")
        for i in range(5):
            self.assertEqual(Client(self.base).call("/api/login", {"code": code, "pin": "0000"}, {"x-forwarded-for": f"10.1.0.{i}"})[0], 401)
        self.assertEqual(Client(self.base).call("/api/login", {"code": code, "pin": "1357"}, {"x-forwarded-for": "10.1.1.1"})[0], 401)

    def test_guessing_is_throttled_and_header_cannot_be_forged(self):
        seen = [Client(self.base).call("/api/login", {"code": f"AAAA{i:04d}"}, {"x-forwarded-for": f"1.2.3.{i}, 10.9.9.9"})[0] for i in range(11)]
        self.assertEqual(seen[-1], 429)

    def test_guesses_sent_all_at_once_are_still_limited(self):
        from concurrent.futures import ThreadPoolExecutor
        _, _, code = self.hire("Burst", "ST-91", "8264")
        go = lambda i: Client(self.base).call("/api/login", {"code": code, "pin": f"{5000 + i}"}, {"x-forwarded-for": "10.77.0.1"})[0]
        with ThreadPoolExecutor(30) as pool:
            seen = list(pool.map(go, range(30)))
        self.assertEqual((seen.count(401), seen.count(429)), (10, 20))
        self.assertEqual(Client(self.base).call("/api/login", {"code": code, "pin": "8264"}, {"x-forwarded-for": "10.77.0.2"})[0], 401)

    def test_right_sign_ins_do_not_use_up_the_limit(self):
        for _ in range(15):
            self.assertEqual(Client(self.base).call("/api/login", {"code": self.ben_code}, {"x-forwarded-for": "10.78.0.1"})[0], 200)

    def test_owner_passcode_guesses_from_an_open_screen(self):
        me = self.owner.call("/api/session")[1]["user"]["id"]
        seen = [self.owner.call(f"/api/staff/{me}/code", {"current": f"wrong-{i}"})[0] for i in range(6)]
        self.assertEqual(seen, [403] * 5 + [429])

    def test_easy_pins_are_refused(self):
        for pin in ("1111", "1234", "9876", "00000000"):
            self.assertEqual(self.owner.call("/api/staff", {"name": "X", "issuer_code": "ST-95", "pin": pin})[0], 400, pin)
        from desk import security
        for weak in ("password1", "12345678", "aaaaaaaa", "abababab", "Sammie123"):
            self.assertTrue(security.too_simple(weak), weak)
        for fine in ("long-passcode", "fresh-pass-1", "2468", "1357", "mango7river"):
            self.assertFalse(security.too_simple(fine), fine)

    def test_sessions_end_even_when_active(self):
        c, uid, _ = self.hire("Old Session", "ST-92", "")
        self.assertEqual(c.call("/api/documents")[0], 200)
        self.db().execute("UPDATE sessions SET created_at = '2020-01-01T00:00:00.000+00:00' WHERE user_id = ?", (uid,))
        self.assertEqual(c.call("/api/documents")[0], 401)

    def test_strangers_cannot_send_large_bodies_or_odd_paths(self):
        big = {"code": "x" * 40000}
        self.assertEqual(Client(self.base).call("/api/login", big, {"x-forwarded-for": "10.79.0.1"})[0], 413)
        self.assertEqual(Client(self.base).call("/api/documents", big)[0], 401)
        for path in ("/static/app.js::$DATA", "/static/app.js%3A%3A$DATA", "/healthz%0A", "/static/..%5Crun.py"):
            self.assertEqual(Client(self.base).call(path)[0], 404, path)

    def test_limits_forget_nobody_when_flooded(self):
        from desk import limits
        t = limits.Throttle(3, 60, scale=False)
        for i in range(limits.MAX_KEYS - 5):
            t.take(f"n{i}")
        for _ in range(3):
            t.take("guesser")
        for i in range(50):
            t.take(f"m{i}")
        self.assertFalse(t.take("guesser"))
        self.assertLessEqual(len(t.hits), limits.MAX_KEYS)
        self.assertEqual(limits.network("2001:db8:1:2::5"), limits.network("2001:db8:1:2:ffff::9"))
        self.assertNotEqual(limits.network("10.0.0.1"), limits.network("10.0.0.2"))

    def test_webhooks_cannot_reach_private_networks(self):
        from unittest import mock
        from desk import delivery
        for host in ("127.0.0.1", "10.0.0.8", "169.254.169.254", "192.168.1.1", "[::1]", "localhost", "printer.local"):
            self.assertFalse(delivery.may_call(host, resolve=False), host)
        self.assertTrue(delivery.may_call("hooks.example.com", resolve=False))
        with mock.patch.object(delivery.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("10.0.0.8", 443))]):
            self.assertFalse(delivery.may_call("looks-public.example.com"))

    def test_deactivated_staff_are_signed_out_at_once(self):
        c, uid, code = self.hire("Temp", "ST-88", "")
        self.owner.call(f"/api/staff/{uid}", {"active": False})
        self.assertEqual(c.call("/api/documents")[0], 401)
        self.assertEqual(c.call("/api/login", {"code": code})[0], 401)

    def test_changing_a_name(self):
        c, uid, _ = self.hire("Wrong Name", "ST-90", "")
        old = self.issue(c)
        self.assertEqual(self.ada.call(f"/api/staff/{uid}", {"name": "Hacked"})[0], 403)
        self.assertEqual(self.owner.call(f"/api/staff/{uid}", {"name": " "})[0], 400)
        self.assertEqual(self.owner.call(f"/api/staff/{uid}", {"name": "Right Name"})[0], 200)
        view = lambda d: json.dumps(self.owner.call(f"/api/documents/{d['id']}")[1])
        self.assertIn("Wrong Name", view(old))
        self.assertIn("Right Name", view(self.issue(c)))
        boss = self.owner.call("/api/session")[1]["user"]
        self.assertEqual(self.owner.call(f"/api/staff/{boss['id']}", {"name": "New Owner"})[0], 200)
        self.assertEqual(self.owner.call("/api/session")[1]["user"]["name"], "New Owner")
        self.owner.call(f"/api/staff/{boss['id']}", {"name": boss["name"]})
        self.assertEqual(Client(self.base).call("/api/login", {"code": self.owner_code, "pin": "long-passcode"})[0], 200)
        self.assertEqual(self.owner.call("/api/integrity", {})[1].get("problems"), [])

    def test_replaced_code_stops_working(self):
        c, uid, old = self.hire("Swap", "ST-89", "")
        new = self.owner.call(f"/api/staff/{uid}/code", {})[1]["login_code"]
        self.assertEqual(c.call("/api/documents")[0], 401)
        self.assertEqual(c.call("/api/login", {"code": old})[0], 401)
        self.assertEqual(c.call("/api/login", {"code": new})[0], 200)

    def test_issued_records_are_locked(self):
        doc = self.ada.call("/api/documents", phone())[1]
        con = self.db()
        for sql in ("UPDATE documents SET total = 1", "UPDATE documents SET customer_name = 'x'", "DELETE FROM documents", "UPDATE devices SET imei = '1'", "DELETE FROM devices",
                    "UPDATE audit SET actor = 'x'", "DELETE FROM audit"):
            with self.assertRaises(sqlite3.IntegrityError, msg=sql):
                con.execute(sql)
        self.assertEqual(self.ada.call(f"/api/documents/{doc['id']}/void", {"reason": "Mistake made"})[0], 403)

    def test_void(self):
        doc = self.issue(self.ada)
        path = f"/api/documents/{doc['id']}/void"
        self.assertEqual(self.owner.call(path, {"reason": ""})[0], 400)
        status, body = self.owner.call(path, {"reason": "Wrong customer"})
        self.assertEqual((status, body["state"], body["void"]["reason"]), (200, "void", "Wrong customer"))
        self.assertEqual(self.owner.call(path, {"reason": "Again please"})[0], 400)
        self.assertEqual(self.ada.call(f"/api/documents/{doc['id']}/email", {})[0], 400)
        found = Client(self.base).call(f"/api/verify/{doc['iss_code']}")[1]["found"]
        self.assertTrue(found["void"])
        self.assertNotIn("Laura", json.dumps(found))
        self.assertEqual(self.owner.call(f"/api/audit?q={doc['number']}")[1]["rows"][0]["detail"]["reason"], "Wrong customer")

    def test_invoice_payments_and_credit_notes(self):
        inv = self.issue(self.ada, "invoice")
        pay = lambda amt, **k: self.ada.call("/api/documents", {"type": "receipt", "request_id": str(uuid.uuid4()),
                                             "invoice_id": inv["id"], "amount_paid": amt, "method": "Cash", **k})
        self.assertEqual(pay("99999")[0], 400)
        status, part = pay("1000")
        self.assertEqual(status, 200, part)
        look = lambda: self.owner.call(f"/api/documents/{inv['id']}")[1]
        self.assertEqual((look()["state"], look()["balance"]), ("part paid", "₦1,419.29"))
        self.assertEqual(self.owner.call(f"/api/documents/{inv['id']}/void", {"reason": "Has a receipt"})[0], 400)
        credit = lambda amt: self.owner.call(f"/api/documents/{inv['id']}/credit",
                                             {"request_id": str(uuid.uuid4()), "amount": amt, "reason": "Goods returned"})
        self.assertEqual(credit("1419.30")[0], 400)
        status, note = credit("419.29")
        self.assertEqual((status, note["number"][:6], note["amount"]), (200, "ST-CRN", "₦419.29"))
        self.assertEqual(pay("")[0], 200)
        self.assertEqual(look()["state"], "paid")
        self.assertEqual(pay("1")[0], 400)
        self.assertEqual(self.ben.call("/api/documents", {"type": "receipt", "request_id": str(uuid.uuid4()), "invoice_id": inv["id"]})[0], 404)

    def test_bad_input(self):
        for change in ({"items": []}, {"items": [{"description": "x", "qty": "0", "price": "5"}]},
                       {"items": [{"description": "x", "qty": "NaN", "price": "5"}]},
                       {"items": [{"description": "x", "qty": "1", "price": "-5"}]},
                       {"items": [{"description": "x", "qty": "1", "price": "1.234"}]},
                       {"items": [{"description": "x", "qty": "1", "price": "1e400"}]},
                       {"customer": {"name": ""}}, {"customer": {"name": "Li 李"}},
                       {"customer": {"name": "x", "email": "bad"}}, {"type": "credit_note"}, {"request_id": "x"},
                       {"amount_paid": "999999"}):
            status, body = self.ada.call("/api/documents", {**sale(), **change})
            self.assertEqual(status, 400, (change, body))

    def test_pdf_and_share_link(self):
        for kind in ("receipt", "invoice"):
            doc = self.issue(self.ada, kind)
            status, pdf = self.ada.call(f"/api/documents/{doc['id']}/pdf")
            self.assertTrue(pdf.startswith(b"%PDF"))
            path = doc["share_url"].replace(self.base, "")
            self.assertEqual(Client(self.base).call(path)[1], pdf)
        self.assertEqual(Client(self.base).call("/d/not-a-token/x.pdf")[0], 404)
        self.assertTrue(self.ada.call("/api/documents/preview", sale())[1].startswith(b"%PDF"))

    def test_owner_is_told_at_once_and_customer_gets_pdf(self):
        con = self.db()
        saved = json.loads(con.execute("SELECT body FROM settings").fetchone()[0])
        saved["webhook_url"] = f"http://127.0.0.1:{self.hook}/hook"
        con.execute("UPDATE settings SET body = ?", (json.dumps(saved),))
        stream = self.owner.http.open(self.base + "/api/events", timeout=10)
        stream.readline()
        start = time.time()
        doc = self.issue(self.ada, email_customer=True)
        lines = []
        while b"event: alert\n" not in lines:
            lines.append(stream.readline())
        self.assertLess(time.time() - start, 2)
        stream.close()
        mine = lambda to: next((m for m in MAIL if m["To"] == to and doc["number"] in m["Subject"]), None)
        owner_mail = wait(lambda: mine("owner@example.com"))
        text = owner_mail.get_body(("plain",)).get_content()
        for part in ("Ada Obi (ST-01)", "Laura Bennett", "₦2,419.29", doc["iss_code"], "WAT"):
            self.assertIn(part, text)
        pdf = next(wait(lambda: mine("laura@example.com")).iter_attachments())
        self.assertEqual((pdf.get_filename(), pdf.get_content()[:4]), (f"{doc['number']}.pdf", b"%PDF"))
        sig, raw = wait(lambda: next((h for h in HOOKS if doc["number"].encode() in h[1]), None))
        import hashlib, hmac
        key = self.owner.call("/api/settings")[1]["webhook_key"]
        self.assertEqual(sig, "sha256=" + hmac.new(key.encode(), raw, hashlib.sha256).hexdigest())
        self.assertEqual(json.loads(raw)["issuer_code"], "ST-01")
        top = self.owner.call("/api/notifications")[1]["items"]
        self.assertIn(doc["number"], [n["body"]["number"] for n in top])

    def test_settings_rules_and_old_documents_keep_their_details(self):
        doc = self.issue(self.ada)
        before = self.ada.call(f"/api/documents/{doc['id']}/pdf")[1]
        for bad in ({"webhook_url": "http://x.com"}, {"currency": "ZZZ"}, {"tax_rate": "101"}, {"business_name": ""},
                    {"counters": {"receipt": 1}}):
            self.assertEqual(self.owner.call("/api/settings", bad)[0], 400, bad)
        self.assertEqual(self.owner.call("/api/settings", {"address": "New address", "cac_number": " BN  0000000 "})[0], 200)
        snap = json.loads(self.db().execute("SELECT snapshot FROM documents WHERE id = ?", (self.issue(self.ada)["id"],)).fetchone()[0])
        self.assertEqual(snap["business"]["cac_number"], "BN 0000000")
        self.assertEqual(self.owner.call("/api/settings", {"cac_number": "9" * 31})[0], 400)
        self.assertEqual(self.ada.call(f"/api/documents/{doc['id']}/pdf")[1], before)
        self.assertEqual(self.owner.call("/api/settings/logo", {"data": "PHN2Zy8+"})[0], 400)

    def test_search_export_and_overview(self):
        self.issue(self.ben, customer={"name": "=Zed & Sons"})
        self.assertEqual(self.owner.call("/api/documents?q=zed")[1]["count"], 1)
        self.assertEqual(self.owner.call("/api/documents?q=%25%25")[1]["count"], 0)
        for status in ("void", "open", "overdue", "paid"):
            self.assertEqual(self.owner.call(f"/api/documents?status={status}")[0], 200)
        self.assertIn("'=Zed & Sons", self.owner.call("/api/export.csv")[1].decode())
        self.assertEqual(len(self.owner.call("/api/overview")[1]["days"]), 30)

    def test_shop_details_and_terms_are_on_every_document(self):
        for body in (phone(), phone("invoice"), sale()):
            doc = self.ada.call("/api/documents", body)[1]
            snap = json.loads(self.db().execute("SELECT snapshot FROM documents WHERE id = ?", (doc["id"],)).fetchone()[0])
            self.assertEqual((snap["business"]["business_name"], snap["business"]["phone"]), ("Sammie Tech and Mobile Hub", "08165979759"))
            words = " ".join(text for _, text in snap["warranty"])
            for part in ("Manufacturing defects", "liquid or water damage", "1 month", "2 weeks (14 days)", "unauthorized third party",
                         "security seals", "IMEI, serial number and condition"):
                self.assertIn(part, words)

    def test_device_receipt(self):
        body = phone(device={"purchase_date": "2026-12-01", "serial": "ab 12-9"})
        status, doc = self.ada.call("/api/documents", body)
        self.assertEqual(status, 200, doc)
        d = doc["devices_full"][0]
        self.assertEqual((d["serial"], d["warranty_until"], doc["amount"][:8]), ("AB12-9", "2026-12-15", "₦161,250"))
        self.assertTrue(doc["signed"])
        self.assertEqual(self.owner.call(f"/api/documents?q={d['imei']}")[1]["count"], 1)
        found = Client(self.base).call(f"/api/verify/{doc['iss_code']}")[1]["found"]
        self.assertIn(d["imei"][-4:], found["devices"][0]["identity"])
        self.assertNotIn(d["imei"], json.dumps(found))
        sha = self.db().execute("SELECT json_extract(snapshot, '$.signature') FROM documents WHERE id = ?", (doc["id"],)).fetchone()[0]
        self.assertEqual(Client(self.base).call(f"/logo/{sha}")[0], 404)  # signatures are never public

    def test_device_rules(self):
        good = new_imei()
        wrong_digit = good[:-1] + str((int(good[-1]) + 1) % 10)
        for device in ({"imei": "123"}, {"imei": wrong_digit}, {"imei": "", "serial": ""}, {"tier": ""}, {"condition": ""}, {"model": ""},
                       {"purchase_date": "2999-01-01"}, {"purchase_date": "soon"}):
            status, body = self.ada.call("/api/documents", phone(device=device))
            self.assertEqual(status, 400, (device, body))
        for signature in ("", png(False), "data:image/png;base64,AAAA", "nonsense"):
            self.assertEqual(self.ada.call("/api/documents", phone(signature=signature))[0], 400)
        self.assertEqual(self.ada.call("/api/documents", phone("invoice", signature=""))[0], 200)
        status, inv = self.ada.call("/api/documents", phone("invoice"))  # one sent anyway is left out
        self.assertEqual((status, inv["signed"]), (200, False))
        twin = phone()
        twin["items"] *= 2
        self.assertEqual(self.ada.call("/api/documents", twin)[0], 400)

    def test_payment_details(self):
        one, two = {"bank": "Test Bank", "number": "0123 456 789", "name": "Sammie Tech"}, {"bank": "Other Bank", "number": "9876543210", "name": "Sammie Tech"}
        add = lambda row, who=self.owner: who.call("/api/accounts", row)[0]
        change = lambda number, **k: self.owner.call(f"/api/accounts/{number}", k)[0]
        sell = lambda kind="receipt", **k: self.ada.call("/api/documents", sale(kind, **k))
        self.assertEqual(sell(method="Bank transfer")[0], 400)  # nothing switched on yet
        for bad in ({}, {**one, "number": "12345"}, {**one, "bank": ""}, {**one, "name": ""}):
            self.assertEqual(add(bad), 400, bad)
        self.assertEqual(add(one, self.ada), 403)
        self.assertEqual(self.ada.call("/api/accounts")[0], 403)
        self.assertEqual((add(one), add(one), add(two)), (200, 400, 200))
        try:
            self.assertEqual(self.ada.call("/api/accounts/9876543210", {"active": False})[0], 403)
            self.assertEqual(change("9876543210", active=False), 200)
            self.assertEqual([a["number"] for a in self.ada.call("/api/form")[1]["accounts"]], ["0123456789"])
            for bad in ("", "9876543210", "5555555555", {"bank": "Mine", "number": "5555555555", "name": "Me"}):  # none chosen, off, typed in
                self.assertEqual(sell(method="Bank transfer", account=bad)[0], 400, bad)
            self.assertEqual(sell("invoice")[0], 400)
            self.assertEqual(sell(method="Card / POS")[1]["account"], "")
            self.assertEqual(sell(method="Cash", account="0123456789")[1]["account"], "")
            doc = sell(method="Bank transfer", account="0123456789")[1]
            self.assertEqual(doc["account"], "Test Bank 0123456789, Sammie Tech")
            alert = next(n["body"] for n in self.owner.call("/api/notifications")[1]["items"] if n["body"]["number"] == doc["number"])
            self.assertIn("0123456789", alert["payment"])
            self.assertEqual(self.owner.call("/api/settings", {"address": "Same shop", "accounts": []})[0], 200)  # settings cannot wipe them
            self.assertEqual(change("9876543210", active=True), 200)
            self.assertEqual(sell("invoice", account="9876543210")[0], 200)
        finally:
            self.assertEqual((change("0123456789", remove=True), change("9876543210", remove=True)), (200, 200))

    def test_battery_health(self):
        look = lambda d: self.ada.call("/api/documents", phone(device=d))
        for given, kept in (("84", 84), ("84%", 84), ("", None)):
            self.assertEqual(look({"battery": given})[1]["devices_full"][0]["battery"], kept)
        self.assertIsNone(look({"battery": "84", "tier": "new"})[1]["devices_full"][0]["battery"])
        for bad in ("0", "101", "good", "84.5", "-5"):
            self.assertEqual(look({"battery": bad})[0], 400, bad)

    def left(self, stock_id):
        return self.owner.call(f"/api/stock/{stock_id}")[1]["qty"]

    def shelve(self, who=None, **data):
        status, body = (who or self.ada).call("/api/stock", data)
        self.assertEqual(status, 200, body)
        return body["id"]

    def test_stock_devices_leave_when_sold_and_return_when_voided(self):
        imei = new_imei()
        entry = {"kind": "device", "model": "iPhone 12", "imei": imei, "tier": "used", "condition": "Clean", "battery": "88", "price": "300,000",
                 "storage": "128 gb", "supplier": "Computer Village"}
        sid = self.shelve(**entry)
        self.assertEqual(self.ben.call("/api/stock", entry)[0], 400)  # already on the list
        self.assertEqual(self.ben.call("/api/stock", {**entry, "imei": new_imei(), "supplier": ""})[0], 400)
        self.shelve(self.ben, **{**entry, "imei": new_imei(), "model": "IPHONE 12"})
        shelf = self.ben.call("/api/stock?q=village")[1]
        self.assertEqual({(s["storage"], s["supplier"]) for s in shelf["rows"]}, {("128GB", "Computer Village")})
        self.assertIn(["iPhone 12, 128GB", 2], shelf["models"])
        self.assertNotIn("supplier", self.ben.call("/api/form")[1]["stock"][0])
        self.assertIn(imei, [s["imei"] for s in self.ben.call("/api/form")[1]["stock"]])
        inv = self.ada.call("/api/documents", phone("invoice", device={"imei": imei}))[1]
        self.assertEqual(self.left(sid), 1)
        pay = lambda amount: self.ada.call("/api/documents", {"type": "receipt", "request_id": str(uuid.uuid4()), "invoice_id": inv["id"], "amount_paid": amount, "signature": png(), "devices": [{"imei": imei, "condition": "Good"}]})[1]
        first, second = pay("1000"), pay("2000")
        self.assertEqual(self.left(sid), 0)
        self.owner.call(f"/api/documents/{first['id']}/void", {"reason": "Wrong amount"})
        self.assertEqual(self.left(sid), 0)
        self.owner.call(f"/api/documents/{second['id']}/void", {"reason": "Sale cancelled"})
        self.assertEqual(self.left(sid), 1)
        self.assertEqual(self.ada.call(f"/api/stock?q={imei}")[1]["rows"][0]["qty"], 1)

    def test_stock_accessories(self):
        sid = self.shelve(kind="item", supplier="Main dealer", name="Type-C cable", qty="5", price="2500")
        self.assertEqual(self.ada.call("/api/stock", {"kind": "item", "name": "type-c CABLE", "qty": "1", "price": "1"})[0], 400)
        sell = lambda qty, name="type-c cable", **k: self.ben.call("/api/documents", sale(items=[{"description": name, "qty": qty, "price": "2500", **k}]))
        self.assertEqual(sell("2")[0], 200)
        self.assertEqual(sell("1", "Cable, long", stock_id=str(sid))[0], 200)
        self.assertEqual(self.left(sid), 2)
        before = self.owner.call("/api/settings")[1]["counters"]["receipt"]
        for qty in ("3", "1.5"):
            self.assertEqual(sell(qty)[0], 400)
        self.assertEqual(self.owner.call("/api/settings")[1]["counters"]["receipt"], before)  # a refused sale uses no number
        self.assertEqual(self.ben.call(f"/api/stock/{sid}/add", {"qty": "10"})[0], 200)
        self.assertEqual(self.left(sid), 12)
        for path in ("remove", "price"):
            self.assertEqual(self.ada.call(f"/api/stock/{sid}/{path}", {"qty": "1", "reason": "Took it home", "price": "1"})[0], 403)
        for bad in ({"qty": "1"}, {"qty": "99", "reason": "Too many"}, {"qty": "0", "reason": "None at all"}):
            self.assertEqual(self.owner.call(f"/api/stock/{sid}/remove", bad)[0], 400)
        self.assertEqual(self.owner.call(f"/api/stock/{sid}/remove", {"qty": "2", "reason": "Damaged"})[0], 200)
        self.assertEqual(self.owner.call(f"/api/stock/{sid}/price", {"price": "3000"})[0], 200)
        self.assertEqual((self.left(sid), self.owner.call(f"/api/stock/{sid}")[1]["price_label"]), (10, "₦3,000.00"))
        self.assertNotIn("worth", self.ada.call("/api/stock")[1])
        self.assertIn("worth", self.owner.call("/api/stock")[1])
        with self.assertRaises(sqlite3.IntegrityError):
            self.db().execute("UPDATE stock_moves SET change = 100")

    def test_stock_cannot_be_oversold_in_parallel(self):
        sid = self.shelve(kind="item", supplier="Main dealer", name="Last few", qty="3", price="100")
        got = []
        ts = [threading.Thread(target=lambda w=w: got.append(w.call("/api/documents", sale(items=[{"description": "Last few", "qty": "1", "price": "100"}]))[0])) for w in [self.ada, self.ben] * 4]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((got.count(200), self.left(sid)), (3, 0))

    def test_each_state_has_its_own_watermark(self):
        from unittest import mock
        from desk import documents
        with mock.patch.object(documents, "_asset", return_value=None), mock.patch.object(documents.pdf, "render") as draw:
            snap = {"business": {"logo": ""}, "signature": ""}
            documents.pdf_bytes(None, {"status": "void", "snapshot": json.dumps(snap), "void_reason": "Typo"})
            self.assertEqual(draw.call_args.args[2], ("VOID", "Typo"))
        doc = self.issue(self.ada)
        issued = self.ada.call(f"/api/documents/{doc['id']}/pdf")[1]
        self.assertNotEqual(issued, self.ada.call("/api/documents/preview", sale())[1])

    def test_a_normal_sale_fits_on_one_page(self):
        extras = [{"description": "USB-C charger", "qty": "1", "price": "15000"}, {"description": "Clear case", "qty": "1", "price": "4000"}]
        body = phone(amount_paid="1000")
        body["items"] = body["items"] + phone()["items"] + extras
        doc = self.ada.call("/api/documents", body)[1]
        pdf = self.ada.call(f"/api/documents/{doc['id']}/pdf")[1]
        self.assertEqual(len(re.findall(rb"/Type /Page\b(?!s)", pdf)), 1)

    def test_warranty_dates(self):
        from desk.devices import warranty_until
        s = {"warranty_new_months": 1, "warranty_used_days": 14}
        for bought, tier, end in ((date(2026, 12, 28), "new", date(2027, 1, 28)), (date(2026, 12, 28), "used", date(2027, 1, 11)),
                                  (date(2027, 1, 31), "new", date(2027, 2, 28)), (date(2028, 1, 31), "new", date(2028, 2, 29))):
            self.assertEqual(warranty_until(bought, tier, s), end)

    def test_same_device_sold_twice_needs_confirming(self):
        imei = new_imei()
        first = self.ada.call("/api/documents", phone(device={"imei": imei}))[1]
        again = phone(device={"imei": imei})
        status, body = self.ben.call("/api/documents", again)
        self.assertEqual(status, 409)
        self.assertIn(first["number"], body["error"])
        status, second = self.ben.call("/api/documents", {**again, "confirm_repeat": True})
        self.assertEqual(status, 200)
        alert = next(n for n in self.owner.call("/api/notifications")[1]["items"] if n["body"]["number"] == second["number"])
        self.assertIn(first["number"], alert["body"]["warning"])
        third = phone(device={"imei": new_imei()})
        doc = self.ada.call("/api/documents", third)[1]
        self.owner.call(f"/api/documents/{doc['id']}/void", {"reason": "Customer changed mind"})
        self.assertEqual(self.ada.call("/api/documents", {**third, "request_id": str(uuid.uuid4())})[0], 200)

    def test_device_invoice_paid_in_parts(self):
        made = phone("invoice", device={"model": "iPhone 11, 128GB, blue", "battery": "84"})
        inv = self.ada.call("/api/documents", made)[1]
        imei, text = new_imei(), lambda d: json.dumps(json.loads(self.db().execute("SELECT snapshot FROM documents WHERE id = ?", (d["id"],)).fetchone()[0])["items"])
        self.assertNotIn(made["items"][0]["device"]["imei"], text(inv))  # never on the invoice, even if it is sent
        self.assertEqual(json.loads(text(inv))[0]["phone"], {"model": "iPhone 11, 128GB, blue", "tier": "used"})
        self.assertEqual(inv["phones"][0]["tier_label"], "Used")
        pay = lambda **k: self.ada.call("/api/documents", {"type": "receipt", "request_id": str(uuid.uuid4()), "invoice_id": inv["id"], "signature": png(), **k})
        which = {"devices": [{"imei": imei, "battery": "84", "condition": "Clean", "model": "Other", "tier": "new"}]}
        self.assertEqual(pay()[0], 400)  # the receipt still needs the IMEI
        self.assertEqual(pay(devices=[{"imei": "490154203237519", "condition": "Clean"}])[0], 400)
        self.assertEqual(pay(signature="", **which)[0], 400)
        for extra in ({"amount_paid": "50000", **which}, {"amount_paid": ""}):  # the second payment already knows the phone
            status, body = pay(**extra)
            self.assertEqual(status, 200, body)
            d = body["devices_full"][0]
            self.assertEqual((d["imei"], d["model"], d["tier"], d["battery"]), (imei, "iPhone 11, 128GB, blue", "Used", 84))
        self.assertEqual(self.owner.call("/api/integrity", {})[1]["problems"], [])
        self.assertEqual(self.owner.call(f"/api/documents/{inv['id']}")[1]["state"], "paid")

    def test_older_invoices_with_an_imei_can_still_be_paid(self):
        from desk import db, devices, documents
        con = self.db()
        con.row_factory = sqlite3.Row
        s = db.get_settings(con)
        old = devices.dated({"model": "iPhone X", "serial": "", "imei": new_imei(), "tier": "used", "condition": "Good", "battery": 80}, documents.today(con), s, documents._day)
        parent = {"id": 0, "local_date": documents.today(con).isoformat()}
        items = documents._receipt_devices(con, [{"description": "iPhone X", "qty": "1", "price": 1, "total": 1, "device": old}], parent, {}, s, documents.today(con))
        self.assertEqual(items[0]["device"]["imei"], old["imei"])

    def test_device_lookup(self):
        body = phone()
        imei = body["items"][0]["device"]["imei"]
        self.ada.call("/api/documents", body)
        look = lambda who, q: who.call(f"/api/devices?q={q}")[1]["rows"]
        self.assertEqual(look(self.ada, imei)[0]["customer"], "Laura Bennett")
        other = look(self.ben, imei)[0]
        self.assertEqual((other["model"], other["customer"], other["doc_id"]), ("iPhone 11", "", None))
        self.assertEqual(look(self.ben, "iPhone"), [])
        self.assertTrue(look(self.owner, "iphone"))

    def test_push(self):
        from desk import push
        from cryptography.hazmat.primitives.asymmetric import ec
        # The worked example published in RFC 8291, appendix A.
        sender = ec.derive_private_key(int.from_bytes(push.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), push.CURVE)
        body = push.encrypt(b"When I grow up, I want to be a watermelon",
                            "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                            "BTBZMqHH6r4Tts7J_aSIgg", sender, push.unb64("DGv6ra1nlYgDCS1FRnbzlw"))
        self.assertEqual(push.b64(body), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
                         "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
        self.assertEqual(self.ada.call("/api/push")[0], 403)
        self.assertEqual(len(push.unb64(self.owner.call("/api/push")[1]["key"])), 65)
        keys = {"p256dh": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4", "auth": "BTBZMqHH6r4Tts7J_aSIgg"}
        for endpoint in ("http://fcm.googleapis.com/x", "https://evil.example/x", "https://fcm.googleapis.com.evil.example/x", "https://127.0.0.1/"):
            self.assertEqual(self.owner.call("/api/push", {"endpoint": endpoint, "keys": keys})[0], 400, endpoint)
        self.assertEqual(self.owner.call("/api/push", {"endpoint": "https://fcm.googleapis.com/fcm/send/test", "keys": keys})[0], 200)
        doc = self.ada.call("/api/documents", phone())[1]
        row = self.db().execute("SELECT payload FROM outbox WHERE kind = 'push' AND doc_id = ?", (doc["id"],)).fetchone()
        for part in (doc["iss_code"], doc["devices_full"][0]["imei"], "Ada Obi (ST-01)", "₦161,250.00", "WAT"):
            self.assertIn(part, json.dumps(json.loads(row[0]), ensure_ascii=False))
        self.owner.call("/api/push/remove", {"endpoint": "https://fcm.googleapis.com/fcm/send/test"})

    def test_owner_login_on_the_computer(self):
        run = lambda typed, **env: subprocess.run([sys.executable, "manage.py", "owner-login"], cwd=ROOT, input=typed, capture_output=True, text=True,
                                                  env={**self.env, "BROWSER": "true", **env}, timeout=60)
        out = run("short\nfirst-pass\nslip-typed\nfresh-pass-1\nfresh-pass-1\n").stdout
        self.assertIn("too short", out)
        self.assertIn("not the same", out)
        code = re.search(r"login code:  (\S+)", out)[1]
        self.assertEqual(self.owner.call("/api/overview")[0], 401)  # the old session has ended
        self.assertEqual(self.owner.call("/api/login", {"code": code, "pin": "fresh-pass-1"})[0], 200)
        with tempfile.TemporaryDirectory() as other:  # a second copy must not touch or be mistaken for this one
            self.assertIn("no owner yet", run("", DATA_DIR=other).stderr)
            start = subprocess.run([sys.executable, "run.py"], cwd=ROOT, env={**self.env, "DATA_DIR": other}, capture_output=True, text=True, timeout=30)
            self.assertIn("Another copy", start.stderr)
        self.assertIn("already running", subprocess.run([sys.executable, "run.py"], cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=30).stdout)
        type(self).owner_code = code
        import hashlib
        con = self.db()
        for token, expires, status in (("good-token", "9999", 200), ("good-token", None, 401), ("old-token", "2000", 401)):
            if expires:
                con.execute("INSERT INTO entry_tokens VALUES (?, 1, ?)", (hashlib.sha256(token.encode()).hexdigest(), expires))
            self.assertEqual(Client(self.base).call("/api/enter", {"token": token})[0], status)

    def test_zz_tampering_is_detected(self):
        self.assertEqual(self.owner.call("/api/integrity", {})[1]["problems"], [])
        con = self.db()
        con.execute("DROP TRIGGER documents_locked")
        con.execute("UPDATE documents SET total = total + 1 WHERE id = 2")
        self.assertTrue(self.owner.call("/api/integrity", {})[1]["problems"])


class RateLimitTest(unittest.TestCase):
    """The same limits a real shop gets, on a server of its own."""

    def test_limits_for_visitors_and_staff(self):
        with tempfile.TemporaryDirectory() as tmp, socketserver.TCPServer(("127.0.0.1", 0), None) as s:
            port = s.server_address[1]
            s.server_close()
            base = f"http://127.0.0.1:{port}"
            env = {**os.environ, "DATA_DIR": tmp, "PORT": str(port), "HOST": "127.0.0.1", "BASE_URL": base, "TRUST_PROXY": "1", "CLIENT_IP_HEADER": "cf-connecting-ip"}
            proc = subprocess.Popen([sys.executable, "run.py"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL)
            try:
                owner = Client(base)

                def up():
                    try:
                        return owner.call("/healthz")[0] == 200
                    except OSError:
                        return False
                wait(up, 20)
                key = (Path(tmp) / "setup.key").read_text()
                self.assertEqual(owner.call("/api/setup", {"key": key, "owner_name": "O", "passcode": "long-passcode"})[0], 200)
                previews = [owner.call("/api/documents/preview", sale())[0] for _ in range(42)]
                self.assertEqual((previews[:40], previews[-1]), ([200] * 40, 429))
                self.assertEqual(owner.call("/api/documents")[0], 200)  # other work goes on
                visitor = [Client(base).call("/api/session", None, {"cf-connecting-ip": "203.0.113.5", "x-forwarded-for": f"9.9.9.{i % 250}"})[0] for i in range(242)]
                self.assertEqual((visitor[239], visitor[-1]), (200, 429))
                self.assertEqual(Client(base).call("/api/session", None, {"cf-connecting-ip": "203.0.113.6"})[0], 200)
            finally:
                proc.terminate()
                proc.wait(10)


if __name__ == "__main__":
    unittest.main()
