"""The panel's own small database: what Synapse doesn't keep. Never message content or passwords."""
import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, admin TEXT NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (
    day TEXT PRIMARY KEY, ts INTEGER NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    token TEXT PRIMARY KEY, ts INTEGER NOT NULL, admin TEXT NOT NULL, note TEXT
);
CREATE TABLE IF NOT EXISTS invite_uses (
    user_id TEXT PRIMARY KEY, token TEXT, ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS federation (
    destination TEXT PRIMARY KEY, first_seen INTEGER NOT NULL, last_checked INTEGER,
    software TEXT, version TEXT, reachable INTEGER, error TEXT
);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()

    def _run(self, sql: str, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _all(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ---- key/value settings ----

    def get(self, key: str, default=None):
        rows = self._all("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set(self, key: str, value):
        self._run("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    # ---- activity log ----

    def log(self, admin: str, action: str, target: str | None = None, detail: str | None = None):
        self._run("INSERT INTO activity(ts,admin,action,target,detail) VALUES(?,?,?,?,?)", (now_ms(), admin, action, target, detail))

    def activity(self, limit: int = 200, offset: int = 0) -> list[dict]:
        return self._all("SELECT * FROM activity ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))

    # ---- daily snapshots ----

    def save_snapshot(self, day: str, data: dict):
        self._run("INSERT INTO snapshots(day,ts,data) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET ts=excluded.ts, data=excluded.data",
                  (day, now_ms(), json.dumps(data)))

    def merge_snapshot(self, day: str, fields: dict, create: bool = True):
        """Adds figures to a day's snapshot without touching the rest (call peaks come in during the day)."""
        with self.lock:
            row = self.db.execute("SELECT data FROM snapshots WHERE day=?", (day,)).fetchone()
            if row is None and not create:
                return
            data = {**(json.loads(row["data"]) if row else {}), **fields}
            self.db.execute("INSERT INTO snapshots(day,ts,data) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET ts=excluded.ts, data=excluded.data",
                            (day, now_ms(), json.dumps(data)))
            self.db.commit()

    def snapshots(self, days: int = 365) -> list[dict]:
        rows = self._all("SELECT day, data FROM snapshots ORDER BY day DESC LIMIT ?", (days,))
        return [{"day": r["day"], **json.loads(r["data"])} for r in reversed(rows)]

    # ---- version/spec history ----

    def add_history(self, kind: str, text: str):
        self._run("INSERT INTO history(ts,kind,text) VALUES(?,?,?)", (now_ms(), kind, text))

    def history(self, limit: int = 100) -> list[dict]:
        return self._all("SELECT * FROM history ORDER BY id DESC LIMIT ?", (limit,))

    # ---- invites made here (with a note to remember who they were for) ----

    def add_invite(self, token: str, admin: str, note: str | None):
        self._run("INSERT OR REPLACE INTO invites(token,ts,admin,note) VALUES(?,?,?,?)", (token, now_ms(), admin, note))

    def invite_notes(self) -> dict[str, dict]:
        return {r["token"]: r for r in self._all("SELECT * FROM invites")}

    def signup_locked(self) -> bool:
        """Sign-up starts locked: nobody joins until an admin opens it and makes an invite."""
        return self.get("signup_locked", True)

    def auto_relock(self) -> bool:
        return self.get("auto_relock", True)

    # ---- which account used which invite (Synapse doesn't record it; the watchdog works it out) ----

    def add_invite_use(self, user_id: str, token: str | None):
        """token None means the account wasn't made with an invite here (made by hand, or before the panel)."""
        self._run("INSERT OR IGNORE INTO invite_uses(user_id,token,ts) VALUES(?,?,?)", (user_id, token, now_ms()))

    def invite_uses(self) -> dict[str, dict]:
        return {r["user_id"]: r for r in self._all("SELECT * FROM invite_uses")}

    # ---- federation ----

    def seen_destination(self, dest: str):
        self._run("INSERT OR IGNORE INTO federation(destination, first_seen) VALUES(?,?)", (dest, now_ms()))

    def update_destination(self, dest: str, software: str | None, version: str | None, reachable: bool, error: str | None):
        self.seen_destination(dest)
        self._run("UPDATE federation SET last_checked=?, software=?, version=?, reachable=?, error=? WHERE destination=?",
                  (now_ms(), software, version, 1 if reachable else 0, error, dest))

    def destinations(self) -> dict[str, dict]:
        return {r["destination"]: r for r in self._all("SELECT * FROM federation")}
