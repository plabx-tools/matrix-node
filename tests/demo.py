"""Try the panel with made-up data and no real server:  python -m tests.demo   then open http://127.0.0.1:8091
Sign in as  admin / correct horse.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from panel.config import Config  # noqa: E402
from panel.store import Store  # noqa: E402
from panel.synapse import Synapse  # noqa: E402
from panel.web import Panel, serve  # noqa: E402
from tests.fake_synapse import DAY, FakeSynapse  # noqa: E402


def main():
    port = int(os.environ.get("DEMO_PORT", "8091"))
    fake = FakeSynapse().start()
    tmp = tempfile.mkdtemp(prefix="panel-demo-")
    cfg = Config(synapse_url=fake.url, server_name=fake.server, bind="127.0.0.1", port=port, db_path=os.path.join(tmp, "demo.db"),
                 media_path=tmp, data_path=None, outside_checks=False, federation_enabled=False, public_host=fake.server, session_hours=8)
    store = Store(cfg.db_path)
    token = Synapse(fake.url).login("admin", "correct horse")["access_token"]
    panel = Panel(cfg, store, background_token=token)
    # Some history so the charts and pages have something to show.
    users = 2
    for d in range(30, 0, -1):
        users += 1 if d % 6 == 0 else 0
        day = time.strftime("%Y-%m-%d", time.gmtime(time.time() - d * DAY / 1000))
        store.save_snapshot(day, {"users": users, "admins": 1, "locked": 0, "active_day": max(1, users - 3 + d % 3),
                                  "active_week": max(1, users - 1 - d % 2), "active_month": users, "new_today": 0,
                                  "rooms": 3, "media_bytes": (30 - d) * 1_900_000})
    panel.checks.daily()
    store.add_invite("OLDTOKEN1234", "@admin:" + fake.server, "Mary's neighbour")
    store.log("@admin:" + fake.server, "Made an invite", "OLDT…", "1 use(s), 7 days, for Mary's neighbour")
    httpd = serve(panel)
    print(f"Demo panel on http://127.0.0.1:{port}  (admin / correct horse)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
