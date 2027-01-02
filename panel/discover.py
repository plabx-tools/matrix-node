"""Finds the address of a Matrix server's Synapse from its server name, so nobody has to know or type it.

Nothing secret is sent while looking. A local Synapse is used only if it says it is that server (its signing-key page
names it), and anything else must be HTTPS at the server name itself or where its .well-known points, as phones find it.
Only an address where Synapse's admin API answers is any use to the panel, so that is checked too.
"""
import json
import urllib.error
import urllib.request

from .serverstore import URL_RE

LOCAL = ("http://127.0.0.1:8008",)   # Synapse's own default, on the panel's machine
TIMEOUT = 6


class NotFound(Exception):
    """No address the panel can use; the message is for the page."""


def fetch(url: str) -> tuple[int, dict]:
    """(status, JSON object) of a GET; status 0 when nothing answers."""
    req = urllib.request.Request(url, headers={"User-Agent": "matrix-node"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            status, raw = r.status, r.read(200_000)
    except urllib.error.HTTPError as e:
        try:
            status, raw = e.code, e.read(200_000)
        except OSError:
            return e.code, {}
    except (OSError, ValueError):   # URLError, timeouts and TLS errors are OSErrors
        return 0, {}
    except Exception:               # http.client's own errors: something answered, but not a web server
        return 0, {}
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def is_matrix(url: str) -> bool:
    status, data = fetch(url + "/_matrix/client/versions")
    return status == 200 and isinstance(data.get("versions"), list)


def admin_answers(url: str) -> bool:
    """Asked with no key, Synapse's admin API says 401. A proxy that hides it says something else."""
    return fetch(url + "/_synapse/admin/v2/users?limit=1")[0] == 401


def find(name: str, local=LOCAL) -> str:
    """The Synapse address for the server called name. Raises NotFound."""
    for url in local:
        if fetch(url + "/_matrix/key/v2/server")[1].get("server_name") == name and admin_answers(url):
            return url
    urls = []
    home = fetch(f"https://{name}/.well-known/matrix/client")[1].get("m.homeserver")
    base = home.get("base_url") if isinstance(home, dict) else None
    if isinstance(base, str) and base.startswith("https://") and URL_RE.match(base.rstrip("/")):
        urls.append(base.rstrip("/"))
    if f"https://{name}" not in urls:
        urls.append(f"https://{name}")
    running = [u for u in urls if is_matrix(u)]
    for url in running:
        if admin_answers(url):
            return url
    if running:
        raise NotFound(f"{name} is running, but it doesn't let this panel manage it from here: its admin API is closed to "
                       "the internet, which is normal. If it has its own panel, manage it there. If it runs on this "
                       "machine, type its local address in the Synapse address field.")
    raise NotFound(f"Couldn't find a Matrix server called {name}. Check the name and that the server is running. "
                   "You can also type its address in the Synapse address field.")
