"""Sign-in lockout, for when the panel is reachable from the internet (public_name, behind Caddy).

Two limits, kept in memory (a restart clears them):
- Per address: IP_LIMIT attempts in IP_WINDOW locks that address out for IP_LOCK. IPv6 counts by /64, since one
  machine usually has a whole /64 to hop around in.
- Per account, internet sign-ins only: ACCOUNT_LIMIT failures in ACCOUNT_WINDOW, from any mix of addresses, pauses
  internet sign-in for that account for ACCOUNT_LOCK. Sign-in through an SSH tunnel (localhost) skips this limit,
  so someone guessing from many addresses can't lock the real operator out for good.

An attempt is counted when it starts, not when it fails, so a burst of simultaneous guesses can't slip past the
limit before the first one is recorded. A correct password takes its attempt back.
"""
import ipaddress
import threading
import time
from collections import deque

IP_LIMIT, IP_WINDOW, IP_LOCK = 5, 15 * 60, 15 * 60
ACCOUNT_LIMIT, ACCOUNT_WINDOW, ACCOUNT_LOCK = 20, 60 * 60, 60 * 60
MAX_KEYS = 10_000


class Locked(Exception):
    def __init__(self, seconds: float, account: bool, new: bool = False):
        super().__init__("locked")
        self.new = new  # this attempt is the one that locked it
        self.minutes = max(1, int(seconds // 60) + (seconds % 60 > 0))
        self.account = account


def address_key(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if a.version == 6 and a.ipv4_mapped:
        return str(a.ipv4_mapped)
    return str(ipaddress.ip_network(f"{a}/64", strict=False)) if a.version == 6 else str(a)


class LoginGuard:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.by_ip: dict[str, deque] = {}
        self.by_account: dict[str, deque] = {}
        self.ip_until: dict[str, float] = {}
        self.account_until: dict[str, float] = {}

    @staticmethod
    def _trim(q: deque, since: float):
        while q and q[0] < since:
            q.popleft()

    def _prune(self, t: float):
        """Forget addresses and accounts with nothing recent, so guesses from many addresses can't fill memory."""
        for d, window in ((self.by_ip, IP_WINDOW), (self.by_account, ACCOUNT_WINDOW)):
            for k in [k for k, q in d.items() if not q or q[-1] < t - window]:
                del d[k]
        for d in (self.ip_until, self.account_until):
            for k in [k for k, u in d.items() if u <= t]:
                del d[k]

    def begin(self, ip: str, account: str, public: bool) -> tuple[str, float]:
        """Call before checking a password. Raises Locked, or returns a ticket for done()."""
        key, acct, t = address_key(ip), account.strip().lower(), self.clock()
        with self.lock:
            if len(self.by_ip) + len(self.by_account) > MAX_KEYS:
                self._prune(t)
            if self.ip_until.get(key, 0) > t:
                raise Locked(self.ip_until[key] - t, account=False)
            if public and self.account_until.get(acct, 0) > t:
                raise Locked(self.account_until[acct] - t, account=True)
            q = self.by_ip.setdefault(key, deque())
            self._trim(q, t - IP_WINDOW)
            if len(q) >= IP_LIMIT:
                self.ip_until[key] = t + IP_LOCK
                q.clear()
                raise Locked(IP_LOCK, account=False, new=True)
            q.append(t)
        return key, t

    def done(self, ticket: tuple[str, float], account: str, public: bool, ok: bool) -> bool:
        """After the check. ok: the password was right (the attempt is taken back). Returns True if this failure
        just paused internet sign-in for the account, so the caller can log it."""
        key, started = ticket
        acct, t = account.strip().lower(), self.clock()
        with self.lock:
            if ok:
                try:
                    self.by_ip.get(key, deque()).remove(started)
                except ValueError:
                    pass
                return False
            if not public:
                return False
            q = self.by_account.setdefault(acct, deque())
            self._trim(q, t - ACCOUNT_WINDOW)
            q.append(t)
            if len(q) >= ACCOUNT_LIMIT:
                self.account_until[acct] = t + ACCOUNT_LOCK
                q.clear()
                return True
            return False

    def failures(self, ip: str) -> int:
        """Recent attempts from this address that weren't taken back (for the slow-down pause)."""
        key, t = address_key(ip), self.clock()
        with self.lock:
            q = self.by_ip.get(key, deque())
            self._trim(q, t - IP_WINDOW)
            return len(q)
