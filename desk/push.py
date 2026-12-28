"""Web Push to the owner's phone or computer, even when the app is closed (RFC 8291, 8292)."""
import base64
import json
import os
import time
import urllib.request
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import config

# Only the browsers' own push services. Anything else is refused, so the server cannot be pointed elsewhere.
SERVICES = ("fcm.googleapis.com", "push.apple.com", "push.services.mozilla.com", "notify.windows.com")
KEY_FILE = config.DATA_DIR / "push.key"
CURVE = ec.SECP256R1()


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text):
    return base64.urlsafe_b64decode(str(text) + "=" * (-len(str(text)) % 4))


def point(public_key):
    return public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def server_key():
    if not KEY_FILE.exists():
        pem = ec.generate_private_key(CURVE).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        try:
            fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(pem)
        except FileExistsError:
            pass
    return serialization.load_pem_private_key(KEY_FILE.read_bytes(), None)


def public_key():
    return b64(point(server_key().public_key()))


def check_subscription(data):
    """Returns a clean subscription or raises ValueError."""
    endpoint = str(data.get("endpoint") or "")
    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.port not in (None, 443) or len(endpoint) > 1000 or not endpoint.isascii()
            or not any(host == s or host.endswith("." + s) for s in SERVICES)):
        raise ValueError("endpoint")
    keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
    p256dh, auth = unb64(keys.get("p256dh", "")), unb64(keys.get("auth", ""))
    ec.EllipticCurvePublicKey.from_encoded_point(CURVE, p256dh)
    if len(auth) != 16:
        raise ValueError("auth")
    return {"endpoint": endpoint, "p256dh": b64(p256dh), "auth": b64(auth)}


def _hkdf(salt, secret, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def encrypt(message, p256dh, auth, sender=None, salt=None):
    """aes128gcm body for one browser. sender and salt are fixed only by the tests."""
    sender, salt = sender or ec.generate_private_key(CURVE), salt or os.urandom(16)
    receiver, mine = unb64(p256dh), point(sender.public_key())
    shared = sender.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(CURVE, receiver))
    ikm = _hkdf(unb64(auth), shared, b"WebPush: info\0" + receiver + mine, 32)
    key = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    return salt + (4096).to_bytes(4, "big") + bytes([len(mine)]) + mine + AESGCM(key).encrypt(nonce, message + b"\x02", None)


def _authorization(endpoint):
    parts, key = urlsplit(endpoint), server_key()
    contact = config.BASE_URL if config.IS_HTTPS else "mailto:" + (config.SMTP_FROM or "owner@example.com")
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": contact}
    body = ".".join(b64(json.dumps(v, separators=(",", ":")).encode()) for v in ({"typ": "JWT", "alg": "ES256"}, claims))
    r, s = utils.decode_dss_signature(key.sign(body.encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={body}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={b64(point(key.public_key()))}"


def build_request(subscription, payload):
    body = encrypt(json.dumps(payload, ensure_ascii=False).encode()[:3000], subscription["p256dh"], subscription["auth"])
    return urllib.request.Request(subscription["endpoint"], body, {
        "Authorization": _authorization(subscription["endpoint"]), "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream", "TTL": "86400", "Urgency": "high"})
