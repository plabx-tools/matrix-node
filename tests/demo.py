"""Try the panel with made-up data and no real server:  python -m tests.demo   then open http://127.0.0.1:8091
Sign in as  admin / correct horse.  Calls are on, with a pretend LiveKit and a few calls going.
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
from tests.fake_livekit import FakeLiveKit  # noqa: E402
from tests.fake_synapse import DAY, FakeSynapse  # noqa: E402


def main():
    port = int(os.environ.get("DEMO_PORT", "8091"))
    fake = FakeSynapse().start()
    lk = FakeLiveKit().start()
    fake.rtc_service_url = lk.url + "/livekit/jwt"
    fake.rtc_features["org.matrix.msc4222"] = False  # so the Calls page shows a fix hint
    for people, minutes in ((3, 42), (2, 7), (4, 95), (0, 2)):
        lk.add_call(people, minutes_ago=minutes)
    tmp = tempfile.mkdtemp(prefix="panel-demo-")
    secret_file = os.path.join(tmp, "livekit_secret")  # a made-up secret in a temporary folder
    Path(secret_file).write_text(lk.secret)
    cfg = Config(synapse_url=fake.url, server_name=fake.server, bind="127.0.0.1", port=port, db_path=os.path.join(tmp, "demo.db"),
                 media_path=tmp, data_path=None, outside_checks=False, federation_enabled=False, public_host=fake.server, session_hours=8,
                 calls_enabled=True, livekit_url=lk.url, livekit_api_key=lk.api_key, livekit_secret_file=secret_file)
    store = Store(cfg.db_path)
    token = Synapse(fake.url).login("admin", "correct horse")["access_token"]
    panel = Panel(cfg, store, background_token=token)
    panel.rtc.wellknown_url = fake.url + "/.well-known/matrix/client"
    # Some history so the charts and pages have something to show.
    users = 2
    for d in range(30, 0, -1):
        users += 1 if d % 6 == 0 else 0
        day = time.strftime("%Y-%m-%d", time.gmtime(time.time() - d * DAY / 1000))
        store.save_snapshot(day, {"users": users, "admins": 1, "locked": 0, "active_day": max(1, users - 3 + d % 3),
                                  "active_week": max(1, users - 1 - d % 2), "active_month": users, "new_today": 0,
                                  "rooms": 3, "media_bytes": (30 - d) * 1_900_000,
                                  "calls_peak": 1 + d % 4 if d % 7 else 0, "call_participants_peak": (2 + d % 4) * (2 if d % 5 else 1) if d % 7 else 0})
    panel.checks.daily()
    store.set("signup_locked", False)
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
