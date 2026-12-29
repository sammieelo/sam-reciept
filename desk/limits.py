"""Rate limits, held in memory. The app runs as one process, so one set of counters covers everything."""
import ipaddress
import os
import threading
import time
from collections import deque

SCALE = float(os.environ.get("RATE_SCALE") or 1)  # raised only by the automated tests
MAX_KEYS = 20000


class Throttle:
    """At most `limit` events per key in any `seconds` window. take() checks and counts in one step,
    so a burst of simultaneous requests cannot slip past."""

    def __init__(self, limit, seconds, scale=True):
        self.limit, self.seconds = max(1, int(limit * SCALE)) if scale else limit, seconds
        self.hits, self.lock = {}, threading.Lock()

    def take(self, key):
        now = time.monotonic()
        with self.lock:
            q = self.hits.get(key)
            if q is None:
                if len(self.hits) >= MAX_KEYS:
                    self._make_room(now)
                q = self.hits[key] = deque()
            while q and q[0] <= now - self.seconds:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True

    def give_back(self, key):
        """Uncounts the latest event, for a sign-in that turned out to be right."""
        with self.lock:
            if self.hits.get(key):
                self.hits[key].pop()

    def _make_room(self, now):
        """Forgets finished windows, then the least recently used keys. Never everyone at once."""
        for key in [k for k, q in self.hits.items() if not q or q[-1] <= now - self.seconds]:
            del self.hits[key]
        if len(self.hits) >= MAX_KEYS:
            for key in sorted(self.hits, key=lambda k: self.hits[k][-1])[:MAX_KEYS // 10]:
                del self.hits[key]


def network(ip):
    """One home or phone gets billions of IPv6 addresses, so those are counted by their /64 network."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if address.version == 6:
        return str(address.ipv4_mapped or ipaddress.ip_network((address, 64), strict=False))
    return str(address)


# Wrong sign-ins, per connection. These never scale, not even in tests.
sign_in = Throttle(10, 15 * 60, scale=False)
owner_passcode = Throttle(5, 15 * 60, scale=False)
code_checks = Throttle(30, 10 * 60)

visitors = Throttle(240, 60)     # anyone not signed in, per connection
signed_in = Throttle(300, 60)    # everything one person does
changes = Throttle(90, 60)       # saving anything
NAMED = {                        # work that is slow or reaches other people, per person
    "pdf": Throttle(40, 60),
    "email": Throttle(60, 60 * 60),
    "test_email": Throttle(5, 10 * 60),
    "upload": Throttle(20, 10 * 60),
    "heavy": Throttle(10, 5 * 60),
}
