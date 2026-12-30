"""Run with: python -m panel   (settings come from environment variables; see README)."""
import os
import signal
import sys
from pathlib import Path

from .config import Config
from .store import Store
from .web import Panel, serve


def main():
    cfg = Config.from_env()
    token = None
    token_file = os.environ.get("PANEL_ADMIN_TOKEN_FILE")
    if token_file:
        token = Path(token_file).read_text().strip() or None
    panel = Panel(cfg, Store(cfg.db_path), background_token=token)
    httpd = serve(panel)
    panel.checks.start()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    where = f"http://{cfg.bind}:{cfg.port}"
    print(f"matrix-panel for {cfg.server_name} on {where} (Synapse at {cfg.synapse_url})", flush=True)
    if cfg.bind not in ("127.0.0.1", "localhost", "::1"):
        print("Warning: listening beyond localhost. Keep this port closed to the internet.", flush=True)
    try:
        httpd.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        panel.checks.stop()
        httpd.server_close()


if __name__ == "__main__":
    main()
