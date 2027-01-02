"""Run with: python -m panel   (settings come from environment variables; see README)."""
import os
import signal
import sys
from pathlib import Path

from . import opauth
from .config import Config, load_servers, public_settings
from .web import LOOPBACK_BINDS, Hub, serve


def read_token(path: str | None) -> str | None:
    if not path:
        return None
    try:
        return Path(path).read_text().strip() or None
    except OSError as e:
        print(f"Can't read admin token file {path}: {e.strerror}", flush=True)
        return None


def default_store(db_path: str) -> str:
    """Servers added or removed on the Servers page: next to the first server's records (/data/panel-servers)."""
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "panel-servers")


def main():
    servers_file = os.environ.get("PANEL_SERVERS_FILE")
    if servers_file:
        hc = load_servers(servers_file)
        # The node runs the panel on the host's network, so any other address (the public IP, the LAN)
        # would expose it. Refuse to start rather than warn.
        if hc.bind not in LOOPBACK_BINDS:
            raise SystemExit(f"Refusing to listen on {hc.bind}: set \"bind\" to 127.0.0.1 in {servers_file} "
                             "and reach the panel through an SSH tunnel.")
        hub = Hub.build(list(hc.servers), operators=hc.operators, token_for=lambda c: read_token(c.admin_token_file),
                        operator_file=hc.operator_file, public_name=hc.public_name, trusted_proxies=hc.trusted_proxies,
                        servers_store=hc.servers_store or default_store(hc.servers[0].db_path))
        hub.node = hc.node or {}
        hub.servers_file = servers_file
    else:
        cfg = Config.from_env()
        ops = tuple(x.strip() for x in os.environ.get("PANEL_OPERATORS", "").split(",") if x.strip())
        name, proxies = public_settings()
        hub = Hub.build([cfg], operators=ops, token_for=lambda c: read_token(c.admin_token_file),
                        operator_file=os.environ.get("PANEL_OPERATOR_FILE") or None, public_name=name,
                        trusted_proxies=proxies,
                        servers_store=os.environ.get("PANEL_SERVERS_STORE") or default_store(cfg.db_path))
    httpd = serve(hub)
    hub.start()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if hub.operator_file:
        if not opauth.read_file(hub.operator_file):
            print(f"Warning: can't read an operator from {hub.operator_file}, so nobody can sign in yet.", flush=True)
        for p in hub.panels.values():
            if not p.background_token:
                print(f"Warning: no admin key for {p.cfg.server_name}; the operator can't manage it.", flush=True)
    elif len(hub.panels) > 1:
        print("Warning: no operator_file, so Matrix admins sign in to the panel. See README, Signing in.", flush=True)
    names = ", ".join(f"{p.cfg.server_name} ({p.cfg.id})" for p in hub.panels.values())
    print(f"matrix-node on http://{hub.bind}:{hub.port} for {names}", flush=True)
    if hub.public_name:
        print(f"Also answering at https://{hub.public_name} through the proxy at {', '.join(hub.trusted_proxies)}, "
              "with the sign-in lockout on.", flush=True)
    if hub.bind not in LOOPBACK_BINDS:
        print("Warning: listening beyond localhost (fine inside Docker only if the port is published on "
              "127.0.0.1). It still answers only to requests for http://localhost.", flush=True)
    try:
        httpd.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        hub.stop()
        httpd.server_close()


if __name__ == "__main__":
    main()
