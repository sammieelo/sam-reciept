"""Hashing for login codes and PINs, session tokens, and the tamper-evident chain."""
import hashlib
import hmac
import json
import re
import secrets

from .config import SECRET

# No 0/O, 1/I/L: codes get read aloud and typed on phones.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32)


def new_login_code():
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalise_code(code):
    return re.sub(r"[^A-Z0-9]", "", str(code or "").upper())[:32]


def code_index(code):
    """Keyed fingerprint used to find the account; useless without the server secret."""
    return hmac.new(SECRET, b"login-code:" + normalise_code(code).encode(), hashlib.sha256).hexdigest()


def hash_secret(value):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(value.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_secret(value, stored):
    try:
        _, salt, digest = stored.split("$")
        actual = hashlib.scrypt(value.encode(), salt=bytes.fromhex(salt), **_SCRYPT)
        return hmac.compare_digest(actual.hex(), digest)
    except (ValueError, AttributeError):
        return False


DUMMY_HASH = hash_secret("not-a-real-code")


def too_simple(value):
    """The PINs and passcodes people try first: 1111, 1234, 9876, password1."""
    low = value.lower()
    steps = {ord(b) - ord(a) for a, b in zip(low, low[1:])}
    return (len(set(low)) == 1 or steps in ({1}, {-1}) or len(low) >= 8 and (len(set(low)) < 4 or low[:4] * (len(low) // 4) == low)
            or any(low.startswith(w) and len(low) - len(w) <= 4 for w in ("password", "passcode", "qwerty", "sammie", "sammietech", "iloveyou", "12345678")))


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def chain_hash(previous, payload):
    """HMAC over the previous link and this record, so editing any record breaks every later link."""
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(SECRET, (previous + "\n" + body).encode(), hashlib.sha256).hexdigest()


def instance_id():
    """Tells one installed copy from another without revealing the key."""
    return hmac.new(SECRET, b"instance", hashlib.sha256).hexdigest()[:16]


def webhook_signature(body):
    return "sha256=" + hmac.new(webhook_key().encode(), body, hashlib.sha256).hexdigest()


def webhook_key():
    return hmac.new(SECRET, b"webhook-signing-key", hashlib.sha256).hexdigest()
