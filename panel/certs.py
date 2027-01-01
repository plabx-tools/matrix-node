"""Certificates: the HTTPS certificate of every name on this node, as phones see it, and why one is missing.

Caddy gets and renews every certificate by itself (Let's Encrypt). The panel can't read Caddy's files, so it asks
the way a phone would: it opens a TLS connection to each name and checks the certificate it gets. Root's side
(mx.py certs, started by matrix-certs.path and every 6 hours) reads Caddy's log for the names it couldn't get a
certificate for and why, and writes that to certs/status/status.json. The panel asks root for a retry by writing
certs/requests/request.json; a retry restarts Caddy, which then tries every missing certificate again at once.
"""
import ipaddress
import json
import os
import socket
import ssl
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

WARN_DAYS = 14          # a 90-day certificate: Caddy renews it with 30 days left, so under 14 means renewing fails
WARN_DAYS_SHORT = 2     # a six-day one (an IP address): Caddy renews it with 2 days left
SHORT_LIFE_DAYS = 7
TIMEOUT = 6


def split_name(name: str) -> tuple[str, int | None]:
    host, _, port = name.rpartition(":") if name.count(":") == 1 else (name, "", "")
    if port.isdigit():
        return host, int(port)
    return name, None


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def node_names(servers: list[dict], rtc_host: str | None, panel_name: str | None) -> list[dict]:
    """Every name Caddy serves on this node: [{"name", "what"}]. servers: [{"id", "server_name"}]."""
    out, seen = [], set()

    def add(name, what):
        name = (name or "").strip().lower()
        if name and name not in seen:
            seen.add(name)
            out.append({"name": name, "what": what})
        elif name:
            next(n for n in out if n["name"] == name)["what"] += ", " + what

    for s in servers:
        add(s["server_name"], f"Matrix server {s['id']}")
    add(rtc_host, "calls")
    add(panel_name, "this panel")
    return out


def _decode(der: bytes) -> dict:
    """The certificate's fields without checking it (the standard library decodes only from a file)."""
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as f:
        f.write(ssl.DER_cert_to_PEM_cert(der))
    try:
        return ssl._ssl._test_decode_cert(f.name)  # noqa: SLF001 (CPython's own decoder)
    except Exception:
        return {}
    finally:
        os.unlink(f.name)


def _field(cert: dict, part: str, key: str) -> str | None:
    for rdn in cert.get(part, ()):
        for k, v in rdn:
            if k == key:
                return v
    return None


def _summary(cert: dict, now: float) -> dict:
    out = {"issuer": _field(cert, "issuer", "organizationName") or _field(cert, "issuer", "commonName"),
           "issuer_cn": _field(cert, "issuer", "commonName"),
           "names": [v for k, v in cert.get("subjectAltName", ()) if k in ("DNS", "IP Address")]}
    try:
        start = ssl.cert_time_to_seconds(cert["notBefore"])
        end = ssl.cert_time_to_seconds(cert["notAfter"])
        out.update(not_before=int(start), not_after=int(end), days_left=round((end - now) / 86400, 1),
                   lifetime_days=round((end - start) / 86400, 1))
    except (KeyError, ValueError):
        pass
    return out


def probe(name: str, public_ip: str | None = None, now: float | None = None, address: str | None = None) -> dict:
    """Connects to name (with its port, or 443) and checks its certificate as a phone would.
    A domain is asked for at 127.0.0.1 (Caddy answers for it there too), an IP address at itself.
    Returns {"verified": bool, "error": str|None, "code": int|None, ...the certificate's fields}."""
    now = now or time.time()
    host, port = split_name(name)
    port = port or 443
    addr = address or (host if is_ip(host) else "127.0.0.1")
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((addr, port), timeout=TIMEOUT) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                return {"verified": True, "error": None, "code": None, **_summary(tls.getpeercert(), now)}
    except ssl.SSLCertVerificationError as e:
        out = {"verified": False, "error": e.verify_message or str(e), "code": e.verify_code}
    except ssl.SSLError as e:
        return {"verified": False, "error": f"TLS failed: {e.reason or e}", "code": None}
    except (OSError, socket.timeout) as e:
        why = "nothing answers" if isinstance(e, ConnectionRefusedError) else (e.strerror or str(e) or "timed out")
        return {"verified": False, "error": f"couldn't connect to port {port}: {why}", "code": None}
    # Not trusted: look at what Caddy sent anyway, to say why.
    raw = ssl.create_default_context()
    raw.check_hostname, raw.verify_mode = False, ssl.CERT_NONE
    try:
        with socket.create_connection((addr, port), timeout=TIMEOUT) as sock:
            with raw.wrap_socket(sock, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
        out.update(_summary(_decode(der), now) if der else {})
    except (OSError, ssl.SSLError):
        pass
    return out


def dns_check(name: str, public_ip: str | None) -> dict:
    """Where the name's DNS points, against this node's public address. An IP name needs no DNS."""
    host, _ = split_name(name)
    if is_ip(host):
        return {"needed": False}
    try:
        found = sorted({a[4][0] for a in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)})
    except socket.gaierror:
        found = []
    out = {"needed": True, "addresses": found}
    if not found:
        out["problem"] = "no DNS record: add an A record for it that points at this server"
    elif public_ip and public_ip not in found:
        out["problem"] = ("its DNS points somewhere else (" + ", ".join(found) + "), not at this server. If it goes "
                          "through a proxy (Cloudflare's orange cloud), switch that to DNS only")
    return out


def acme_hint(error: str) -> str:
    """Let's Encrypt's reason, in plain words."""
    e = (error or "").lower()
    if "ratelimited" in e or "too many certificates" in e or "rate limit" in e:
        return "Let's Encrypt's weekly limit for this name is used up: wait (up to a week), then retry"
    if "acme:error:dns" in e or "nxdomain" in e or "no valid a records" in e or "servfail" in e:
        return "Let's Encrypt couldn't find the name's DNS record: check it, then retry"
    if "acme:error:caa" in e or "caa record" in e:
        return "the domain's CAA record doesn't allow Let's Encrypt: add letsencrypt.org to it, or remove it"
    if "acme:error:unauthorized" in e or "invalid response" in e or "404" in e:
        return ("Let's Encrypt reached a different server than this one: the DNS record points elsewhere or through "
                "a proxy")
    if "acme:error:connection" in e or "timeout" in e or "connection refused" in e or "firewall" in e:
        return "Let's Encrypt couldn't reach this server on port 80: open ports 80 and 443 to the internet"
    if "no such host" in e or "lookup" in e:
        return "Caddy couldn't reach Let's Encrypt (this server's DNS or internet connection)"
    return "Caddy couldn't get the certificate; the reason is below"


def classify(p: dict, dns: dict, caddy: dict | None) -> tuple[str, str]:
    """(level, text): ok / warn / bad, and what to do."""
    caddy = caddy or {}
    failing = caddy.get("state") == "failed"
    if p.get("verified"):
        left = p.get("days_left")
        short = (p.get("lifetime_days") or 90) <= SHORT_LIFE_DAYS
        if left is not None and left < (WARN_DAYS_SHORT if short else WARN_DAYS):
            why = acme_hint(caddy.get("error", "")) if failing else "Caddy hasn't renewed it in time"
            return "warn", f"Expires in {left:g} days. {why}."
        if dns.get("problem"):
            return "warn", f"Valid, but {dns['problem']}: renewing it will fail."
        return "ok", "Valid" + (f", renewed by Caddy ({left:g} days left)" if left is not None else "")
    code, err = p.get("code"), p.get("error") or "no certificate"
    local = "caddy local authority" in (p.get("issuer_cn") or "").lower() or "caddy" in (p.get("issuer") or "").lower()
    if dns.get("problem"):
        lead = f"No valid certificate: {dns['problem']}"
    elif failing:
        lead = f"No valid certificate: {acme_hint(caddy.get('error', ''))}"
    elif code == 10:
        lead = "The certificate has expired, and Caddy hasn't renewed it"
    elif local or code in (18, 19, 20, 21):
        lead = "Caddy hasn't got a real certificate yet (it shows its own stand-in, which phones don't trust)"
    elif code == 62:
        lead = "Caddy sent a certificate for another name: it hasn't got this one yet"
    else:
        lead = f"No valid certificate ({err})"
    return "bad", lead + "."


def read_status(certs_dir: str | None) -> dict:
    """Root's report (mx.py certs): {"updated_ts", "request_ts", "names": {name: {state, ts, error}}}."""
    if not certs_dir:
        return {}
    try:
        data = json.loads((Path(certs_dir) / "status" / "status.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_request(certs_dir: str, action: str, by: str) -> dict:
    req = {"action": action, "requested_ts": int(time.time() * 1000), "requested_by": by[:100]}
    folder = Path(certs_dir) / "requests"
    tmp = folder / "request.tmp"
    tmp.write_text(json.dumps(req) + "\n")
    os.replace(tmp, folder / "request.json")
    return req


def read_request(certs_dir: str | None) -> dict:
    if not certs_dir:
        return {}
    try:
        data = json.loads((Path(certs_dir) / "requests" / "request.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def report(names: list[dict], public_ip: str | None, certs_dir: str | None, probe_fn=probe, dns_fn=dns_check) -> dict:
    """The Certificates page: every name, its certificate, DNS and Caddy's last word on it."""
    status = read_status(certs_dir)
    caddy_names = status.get("names") if isinstance(status.get("names"), dict) else {}
    rows = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        found = list(pool.map(lambda n: (probe_fn(n["name"], public_ip), dns_fn(n["name"], public_ip)), names))
    for n, (p, dns) in zip(names, found):
        caddy = caddy_names.get(split_name(n["name"])[0])
        level, text = classify(p, dns, caddy)
        rows.append({**n, "level": level, "text": text, "cert": p, "dns": dns,
                     "caddy": caddy if caddy and caddy.get("state") == "failed" else None})
    req = read_request(certs_dir)
    pending = bool(req) and req.get("requested_ts") != status.get("request_ts")
    return {"names": rows, "public_ip": public_ip, "root": bool(certs_dir), "root_updated_ts": status.get("updated_ts"),
            "pending": req.get("action") if pending else None,
            "checked_ts": int(time.time() * 1000)}


def notices(rep: dict) -> list[dict]:
    """For the Overview page: one line per name that needs attention."""
    out = []
    for r in rep.get("names", []):
        if r["level"] != "ok":
            out.append({"level": "bad" if r["level"] == "bad" else "warn",
                        "text": f"Certificate for {r['name']} ({r['what']}): {r['text']} See Certificates."})
    return out
