# matrix-node

An internal web panel for running a private Matrix (Synapse) server: invites and the sign-up lock, users, rooms,
reports, announcements, media, user tracking, Matrix spec and Synapse version tracking, and federation. Built for
the PeerChat servers. **For admins only.** By default it's reached through an SSH tunnel; it can also be opened at
its own HTTPS name behind Caddy, with a sign-in lockout (see [From the internet](#from-the-internet)).

This repo also holds **`server/`**, the scripts that set up the Matrix node the panel runs on (Synapse servers,
Caddy, LiveKit and the panel itself): see [server/README.md](server/README.md). `release/deploy.sh` deploys both.

- One small Python program. **Standard library only**: no packages to install, nothing fetched by the page.
- Talks to Synapse's Admin API with the signed-in admin's own token, or with each server's admin key when the panel's operator signs in. The token stays on the server and never reaches the browser.
- Keeps its own small SQLite database for what Synapse doesn't: daily snapshots, version history, the federation history, invite notes and the activity log. Never message content or passwords.

## What it does

| Page | |
|---|---|
| Overview | People, weekly activity, rooms, sign-up state, media stored, disk space, and notices such as security updates and unreachable servers. |
| Sign-up & invites | Sign-up **starts locked**: nobody can join a new server until you open it. Make one invite per person (1 use, a few days, a private note saying who it's for), shown as a printable QR card for PeerChat. When someone joins, the panel matches their account to the invite they used ("Joined as"), and by default **locks sign-up again** once no invites are left. Cancel invites. While locked, a watchdog removes any invite within 30 seconds, including one made from the PeerChat app. The Overview warns in red if Synapse would let anyone sign up without an invite. |
| Users | Search; per person: make or remove admin, reset password, devices, rooms and storage; create an account by hand. **Not following the rules?** Mute (can read, can't post; needs `msc3823_account_suspension`), Ban (locked out until you unban; nothing deleted), or **Remove from the network**: signed out at once, optionally every message and uploaded file deleted, then the account is closed and erased and the username can never be reused (type the ID to confirm). |
| Rooms | Member counts and encryption (never content); block or delete. The Overview warns about any room that isn't end-to-end encrypted. |
| Reports | Reported messages: reporter, author, reason; dismiss. |
| Announcements | A server notice to everyone or one person. Needs `server_notices` set up in `homeserver.yaml`. |
| Media | Storage by person, quarantine a person's uploads, delete media unused for 30+ days. |
| Calls | Voice and video call setup checks with fix hints, calls happening now (people per call, how long each has run), and the busiest moment of each day. See [Calls](#calls). |
| User tracking | Daily snapshots charted: people and active day/week/month, new sign-ups, storage, and call peaks. |
| Specs & versions | Spec versions, room versions and unstable features this server supports; the latest Synapse and Matrix spec from GitHub; Synapse security advisories marked "update needed" when this server is older than the fix; a history of changes. |
| Federation | **Choose which servers this one federates with**: turn federation on or off, add a server, allow or block it, remove it. It's an allow-list: every server not on it is refused. On a node, the other groups are one click away and each shows whether it allows this one back. Lists the public rooms people on allowed servers could join. Also whether it's on, a self-check (HTTPS and certificate, `.well-known`, signing keys, the federation port when on), and every server that connected: software, version, failures, **Retry now**. |
| Activity log | Everything done in the panel, by whom and when. |
| Certificates | Every name on the node (each server, calls, the panel) with its HTTPS certificate as a phone sees it: valid or not, who issued it, days left, where its DNS points. When one is missing it says why in plain words (no DNS record, DNS pointing elsewhere or through a proxy, port 80 blocked, Let's Encrypt's weekly limit, a CAA record) from the certificate itself, a DNS lookup and Caddy's log. **Retry missing certificates** (the operator, on a node) restarts Caddy, which asks Let's Encrypt again at once. The Overview warns about any certificate that is missing or close to expiring. See [Certificates](#certificates). |
| Add or remove servers | (The operator only.) Add a Matrix server with all its settings, change one added here, remove one, or show a removed one again. See [Adding and removing servers](#adding-and-removing-servers). |

Not yet (phase 2): editing the rest of `homeserver.yaml` from the panel (upload limits), refused federation
attempts from the Synapse log, and two-factor sign-in. Synapse's API doesn't record which invite each person
used, so the panel works it out: every 30 seconds it notices an invite's use count going up and ties the new
account to it. With one-person invites that's exact. Accounts made before the panel was watching aren't matched.

## Running it

Next to Synapse with Docker: see `compose.example.yaml`. The port is published on the server's **localhost only**.
From your computer:

```sh
ssh -L 8090:localhost:8090 you@your-server
# then open http://localhost:8090 and sign in with a Matrix admin account
```

The panel answers only to requests addressed to `localhost`, `127.0.0.1` or `[::1]` (any port), and changes must
come from that same `http://` page. A request for any other name or address (a VPN or LAN IP, or a website that
points its own name at 127.0.0.1 to reach your tunnel) gets `421`. With `PANEL_SERVERS_FILE`, where the panel shares
the host's network, it refuses to start on any `bind` other than loopback.

### From the internet

Set `PANEL_PUBLIC_NAME` (or `"public_name"` in the servers file) to a name of its own, like `panel.example.org`,
and put a reverse proxy on the same machine in front of it:

```
panel.example.org {
	reverse_proxy 127.0.0.1:8090 {
		header_up X-Forwarded-For {remote_host}
	}
}
```

The panel then also answers at `https://panel.example.org`, but only for requests that come from the proxy's address
(`PANEL_TRUSTED_PROXIES` / `"trusted_proxies"`, default `127.0.0.1,::1`) with `X-Forwarded-Proto: https` and
`X-Forwarded-For`. It still listens on localhost only, and the SSH tunnel keeps working. From the internet:

- Changes must come from `https://<public name>`. The session cookie is `Secure`, and pages send HSTS.
- **Sign-in lockout.** 5 sign-in attempts from one address within 15 minutes lock that address out for 15 minutes
  (IPv6 counts by /64). A correct password takes its attempt back. 20 wrong passwords for one account within an
  hour, from any mix of addresses, pause internet sign-in for that account for an hour. **The SSH tunnel skips the
  account pause**, so someone guessing from many addresses can't lock you out completely. Each wrong password also
  waits a little longer (1 second per recent failure from that address, up to 5).
- Lockouts and every internet sign-in (with its address) go in the Activity log.
- The lockout lives in memory, so restarting the panel clears it.

Two-factor sign-in isn't there yet, so keep a long random operator password while it's public: mx.py makes a
40-character one, and the panel's Change password page can make one the same way.
Inside Docker with a published port (not host networking), the proxy shows up as the Docker bridge's gateway
address: set `PANEL_TRUSTED_PROXIES` to it.

Or directly with Python 3.11+:

```sh
PANEL_SERVER_NAME=chat.example.org PANEL_SYNAPSE_URL=http://localhost:8008 python3 -m panel
```

| Variable | Default | |
|---|---|---|
| `PANEL_SERVER_NAME` | (required) | The Matrix server name, the part after `:` in user IDs. |
| `PANEL_SYNAPSE_URL` | `http://localhost:8008` | Where Synapse listens, seen from the panel. |
| `PANEL_BIND` / `PANEL_PORT` | `127.0.0.1` / `8090` | Keep it on localhost. |
| `PANEL_DB` | `./panel.db` | The panel's own database. |
| `PANEL_MEDIA_PATH`, `PANEL_DATA_PATH` | unset | Folders whose disk space the Overview shows. |
| `PANEL_ADMIN_TOKEN_FILE` | unset | A file holding an admin access token, so the daily checks and the sign-up lock run while nobody is signed in. Without it they run only during a signed-in session. Keep the file `chmod 600` and out of git. |
| `PANEL_OUTSIDE_CHECKS` | `true` | Daily checks against GitHub's public release pages (Synapse, the Matrix spec, Synapse advisories). They send nothing about the server. |
| `PANEL_FEDERATION_ENABLED` | `false` | Match your `homeserver.yaml`. Ignored once `PANEL_FEDERATION_DIR` has an applied change. |
| `PANEL_FEDERATION_DIR` | unset | Lets the Federation page change federation: a folder with `requests/` (the panel writes) and `applied/` (something run as root applies the change and reports back, like `server/mx.py federation`). Unset: the page only shows the state. |
| `PANEL_PUBLIC_HOST` | the server name | The host phones connect to, for the self-check. |
| `PANEL_SESSION_HOURS` | `8` | The longest a sign-in lasts. It also ends after an hour idle. |
| `PANEL_CALLS_ENABLED`, `PANEL_LIVEKIT_*`, `PANEL_RTC_JWT_URL` | | For voice and video calls: see [Calls](#calls). |
| `PANEL_OPERATOR_FILE` | unset | The panel's own operator account (see [Signing in](#signing-in)). Set: only the operator signs in, and `PANEL_ADMIN_TOKEN_FILE` is needed. |
| `PANEL_PUBLIC_NAME` | unset | The panel's own HTTPS name, behind a proxy on this machine. See [From the internet](#from-the-internet). |
| `PANEL_TRUSTED_PROXIES` | `127.0.0.1,::1` | The proxy's address as the panel sees it. Only it may use the public name. |
| `PANEL_SERVERS_STORE` | `panel-servers/` beside `PANEL_DB` | Where servers added or removed in the panel are kept. See [Adding and removing servers](#adding-and-removing-servers). |
| `PANEL_OPERATORS` | unset | Without an operator file: comma-separated Matrix IDs allowed to sign in. Unset: any server admin. |

### Several servers

One panel can manage several Matrix servers on the same machine. Set `PANEL_SERVERS_FILE` to a JSON file, and the
`PANEL_*` variables above are ignored:

```json
{
  "bind": "127.0.0.1", "port": 8090, "session_hours": 8,
  "operator_file": "/run/panel-operator/panel_operator",
  "defaults": {"calls_enabled": true, "livekit_url": "http://127.0.0.1:7880", "livekit_api_key": "panel"},
  "servers": [
    {"id": "alpha", "server_name": "alpha.example.org", "synapse_url": "http://127.0.0.1:8101",
     "db_path": "/data/alpha.db", "admin_token_file": "/run/tokens/alpha"},
    {"id": "tango", "server_name": "tango.example.org", "synapse_url": "http://127.0.0.1:8102",
     "db_path": "/data/tango.db", "admin_token_file": "/run/tokens/tango"}
  ]
}
```

Each server entry takes the same settings as the variables, in lower case without `PANEL_` (`synapse_url`,
`rtc_jwt_url`, `livekit_secret_file`, …). `defaults` applies to every server.

- With `operator_file`, the operator signs in once and manages every server with each server's `admin_token_file`.
  A server without that file can't be managed. See [Signing in](#signing-in).
- Without it (the older way), an operator signs in with a Matrix admin account on one server (the "Account on" menu),
  and only accounts in `operators` can. The panel uses that session on that server and the `admin_token_file` on the
  others.
- A menu at the top switches between servers. "All servers" shows users, rooms and health for each one.
- The API is `/api/s/<id>/…` for each server. Sign-in, `/api/me` and `/api/servers` are shared.

[server/](server/) generates this file for a node.

### Adding and removing servers

Signed in with the operator account, **Add or remove servers** (in the menu) lists every server the panel manages.

- **Add a server** on a node makes a new Matrix server on the same machine. Type its domain (pointed at the machine
  first), or choose *No domain* to use the machine's IP address. No Matrix username, password or key is needed: root on
  the machine (`matrix-create.path`, `mx.py create-requests`) runs `new-group.sh`, which makes the server's admin
  account and gives the panel its key. The page shows each step; if one fails it says why, and *Try again* picks up
  where it stopped. Only the operator can do this. Servers made over SSH with `new-group.sh` show up by themselves.
- **Connect a server from another machine** (on a panel that isn't on a node, this is *Add a server*) takes a short
  id, the Matrix server name, and an admin key. The panel finds the Synapse address itself: a Synapse on port 8008 of
  this machine that says it is that server, else the address in the server's `.well-known`, else the server name over
  HTTPS, and only where the admin API answers. Nothing secret is sent while it looks. Type the address only if it can't
  be found. For the admin key, paste an admin access token, or give a server admin's username and password and the panel signs in once to
  make its own key (the password isn't kept). Optional: the Synapse address, the public address, disk folders, federation, the daily
  checks, and the call settings (LiveKit address, key and secret). Before saving, the panel checks that Synapse
  answers, that the key belongs to an account on that server name, and that the account is a server admin. Tick
  *Save without checking* (under Optional settings) to skip that.
- **Edit** changes a server added here. Its records stay. Empty key or secret fields keep the saved ones.
- **Remove** asks twice: an *Are you sure?* pop-up, then a second one where you type the **whole server name**
  (pasting is off, and the button stays off until it matches exactly). The panel checks the typed name again
  before it removes anything. Then it deletes everything it keeps about that server: its records database
  (activity log, daily figures, invite notes) and, for a server added here, its saved keys. **The Matrix server
  itself is never touched**: no account, room or message changes. The panel's only server can't be removed.
- Servers from the servers file can't be edited here (change them on the server; on a node, `mx.py`). Removing one
  hides it from the panel even after `mx.py sync`; it's listed under *Removed from the panel* with **Show again**,
  which brings it back with empty records.
- Every add, change and removal goes in each server's Activity log.

The panel keeps this in a folder of its own, `servers_store` in the servers file (or `PANEL_SERVERS_STORE`). The
default is `panel-servers/` next to the first server's records, which is `/data/panel-servers` on a node:

```
panel-servers/servers.json        servers added here, and servers-file servers removed here
panel-servers/keys/<id>.token     each added server's admin key (chmod 600, never sent to the page)
panel-servers/keys/<id>.livekit   its LiveKit secret, if given
panel-servers/<id>.db             its records
```

It must be writable by the panel's user (uid 10001). Only the operator account can add or remove servers. With
Matrix admin sign-in, the page only explains why.

### Signing in

There are two ways to sign in:

- **The panel's operator account (recommended for several servers).** One username and password that belong to the
  panel, not to any Matrix server. The file holds one line, `name:<scrypt hash>`; make it with
  `python3 -m panel.opauth operator > panel_operator` (it asks for the password), keep it `chmod 600`, and point
  `operator_file` (or `PANEL_OPERATOR_FILE`) at it. The panel reads it at each sign-in, so a new password works
  without a restart. Activity is logged as the operator's name.
  The operator can change the password in the panel (**Change password**, under their name): it asks for the current
  password (wrong ones count in the sign-in lockout), needs 16 or more characters, rewrites the file and signs out
  every other session. For that the file must be in a folder the panel's user (uid 10001) can write; mount the
  folder, not the file. Read-only, the page says to change it on the server instead.
- **A Matrix server admin account.** The panel signs you in through Synapse and acts with your own session.

Either way, the account behind each server's admin key (normally `@admin:<server>`) is protected: the panel won't
reset its password, ban, mute, remove or un-admin it, or remove its devices, because that would break the key.

## Certificates

Caddy gets every certificate from Let's Encrypt and renews it by itself: a domain's lasts 90 days (renewed with
about 30 left), an IP address's six days (renewed with about 2 left). The panel doesn't handle certificates or keys
itself; it checks them the way a phone does and explains what's wrong.

- **The check.** For each name the panel opens an HTTPS connection (a domain at 127.0.0.1 with its name, an IP
  address at itself, on the name's own port such as `:8449` or `:8443`) and checks the certificate against the
  usual trusted authorities. It also looks up the name's A record and compares it with the node's public address.
  The page checks each time it opens; the Overview reuses the last check (at most 6 hours old).
- **Warnings.** Red: no valid certificate (Caddy's stand-in from its own authority, another name's certificate,
  expired, nothing listening). Yellow: valid but under 14 days left (2 for an IP address's), which means renewing
  is failing, or valid but the DNS no longer points here, so the next renewal will fail.
- **Caddy's side** (on a node). `mx.py certs` reads the last 72 hours of Caddy's log for each name's last success
  or failure and writes it to `/opt/matrix/certs/status/status.json`; the page shows the error and what it means.
  It runs every 6 hours (with `mx.py livekit-cert`) and when the panel asks for a retry.
- **Retry.** Caddy backs off after failures (up to a day). **Retry missing certificates** saves a request in
  `certs/requests/`; root (`matrix-certs.path`) restarts Caddy, waits a minute and reads its log again. At most one
  restart every 5 minutes, because Let's Encrypt allows only a few failed tries an hour. Fix the DNS or firewall
  first.

Without a node (the panel on its own), the page still checks every name; the retry and Caddy's log need `mx.py`.

## Android app

`android/` is a phone app for the panel. It signs in at the panel's public HTTPS name with the same accounts and
sign-in lockout, and covers the overview, sign-up and invites (with QR codes), users, reports, rooms,
announcements, calls, the activity log, and (for the operator) adding and removing servers. See
[android/README.md](android/README.md). Built APKs are in `release/vX.Y.Z/`.

A feature added to or removed from the panel must be added to or removed from the app too, so the two stay in step.

## Calls

PeerChat makes voice and video calls with MatrixRTC (Element Call inside the app). Calls don't go through Synapse:
they need these parts on the server, and the **Calls** page checks each one:

| Check | What it looks at | |
|---|---|---|
| Call address in `.well-known` | `https://<server name>/.well-known/matrix/client` has `org.matrix.msc4143.rtc_foci` with a `livekit` entry and its `livekit_service_url`. | This is how the app finds the call service. |
| Call sign-in service | `GET <livekit_service_url>/healthz` answers 200. | lk-jwt-service, the MatrixRTC authorization service: it swaps a Matrix sign-in for a LiveKit token. |
| Synapse features | `/_matrix/client/versions` lists `org.matrix.msc4140` (delayed events: `max_event_delay_duration: 24h`), `org.matrix.msc3266` (room summary: `experimental_features: msc3266_enabled: true`) and `org.matrix.msc4222` (`msc4222_enabled: true`). | Each is reported separately, with the line to add to `homeserver.yaml`. |
| LiveKit media server | `GET <PANEL_LIVEKIT_URL>/` answers 200. | The SFU that carries the audio and video. Phones also need its UDP ports (50000–60000 by default) and TCP 7881. |
| Live call numbers | The panel's LiveKit key can list rooms. | Only when the key is set. |
| TURN from Synapse | `/_matrix/client/v3/voip/turnServer` | Information only: calls use LiveKit's own TURN, so none here is fine. |

With a LiveKit API key, the page also shows the calls happening now: people per call and how long each has run,
from LiveKit's server API (`ListRooms`, `ListParticipants`, with a token signed by the panel that lasts one minute).
The background loop samples it every 30 seconds and keeps the day's busiest moment (`calls_peak`,
`call_participants_peak` in the daily snapshot), charted on the Calls and User tracking pages. Counts and
durations only: call names are LiveKit's random codes, shown shortened, and who is in a call is never shown.
Calls are end-to-end encrypted; nothing on the server can hear them.

The setup checks also run with the daily checks (they show on the Federation page's self-check). With
`PANEL_CALLS_ENABLED=true` the Overview shows a notice for each failing check and a card with the calls now; they
are re-checked hourly.

| Variable | Default | |
|---|---|---|
| `PANEL_CALLS_ENABLED` | `false` | Show call warnings and the call count on the Overview. The Calls page works either way. |
| `PANEL_LIVEKIT_URL` | unset | LiveKit's address as the panel sees it, e.g. `http://livekit:7880` (`ws://`/`wss://` work too). |
| `PANEL_LIVEKIT_API_KEY` | unset | A key from LiveKit's `keys:` setting. Best a key of its own for the panel. |
| `PANEL_LIVEKIT_SECRET_FILE` | unset | A file holding that key's secret. Like `PANEL_ADMIN_TOKEN_FILE`: keep it `chmod 600`, in `private/` (ignored by git), and **never commit it**. The secret is read when needed, used only to sign tokens, and never sent to the browser or logged. |
| `PANEL_RTC_JWT_URL` | from `.well-known` | The authorization service's address, if the panel should reach it some other way than the public one (e.g. `http://lk-jwt-service:8080`). |

## Security

- Only the operator (with an operator file) or Synapse **server admins** can sign in. A failed sign-in slows the
  next attempt from that address, and too many lock it out (see [From the internet](#from-the-internet)). Attempts
  are counted when they start, so a burst of guesses at once can't get past the limit.
- The session cookie is `HttpOnly` and `SameSite=Strict`. Every change needs the page's own header and a matching origin.
- A strict Content-Security-Policy: no inline scripts or styles, nothing loaded from elsewhere, no framing.
- Dangerous actions ask first. Deactivating, deleting rooms and deleting media make you type to confirm, removing a server asks twice and needs its whole name typed, and everything is logged.
- You can't ban, mute, remove, reset the password of or remove admin from your own account, or the account behind a
  server's admin key.
- Deleting someone's messages uses Synapse's redaction admin API (Synapse 1.116 or newer). It runs in the background,
  while they're still in their rooms; the account is closed when it finishes, or after 6 hours. Needs
  `PANEL_ADMIN_TOKEN_FILE` (or someone signed in) for the background part.

## Development

```sh
python3 -m unittest discover -s tests -t .   # end-to-end tests against a pretend Synapse
python3 -m tests.demo                         # the panel with made-up data at http://127.0.0.1:8091 (admin / correct horse)
```

The QR code encoder (`panel/qr.py`) follows the structure of Project Nayuki's MIT-licensed qrcodegen, rewritten. It was
checked by decoding its output with ZXing.

## Installing a node

A release is one file, `release/vX.Y.Z/matrix-node-vX.Y.Z.sh`, next to the Android app
(`matrix-panel-vX.Y.Z.apk`) and their `SHA256SUMS`. It holds the panel and the node scripts (`server/`), and sets up
any Ubuntu 24.04+ machine with its first Matrix server running:

```sh
sudo bash matrix-node-vX.Y.Z.sh      # no domains: the first server at https://<IP>, the panel at https://<IP>:8443
sudo bash matrix-node-vX.Y.Z.sh --server-name chat.example.org --panel-host panel.example.org --rtc-host rtc.example.org
```

| Option | |
|---|---|
| `--panel-host NAME` | The panel, and the phone app's connection, at `https://NAME` on port 443, with the sign-in lockout. Left out: `https://<IP>:8443`. `off`: SSH tunnel only. |
| `--rtc-host NAME` | Where calls go for every Matrix server on the node. Left out: the machine's IP address. |
| `--server-name NAME` | The first Matrix server's name, a domain pointing here. It's part of every user ID and **can't be changed later**. Left out: the machine's IP address, so nothing needs DNS. `none`: no first server. Refused on a node that already has other servers. |
| `--ip IP` | The machine's public IPv4 address, if it can't be detected. |

DNS names must point at the machine without a proxy (on Cloudflare: "DNS only"). Settings are kept after the first
run. The installer puts in Docker and the firewall, writes `/opt/matrix`, makes the node's keys and the panel's
operator account (`admin`), starts Caddy and LiveKit, makes the first Matrix server (short name `main`), starts the
panel and prints its address, username and password (`sudo matrix-login` shows them again). On a node with no server
yet, running it again makes one. Add more servers with:

```sh
cd /opt/matrix && ./new-group.sh alpha alpha.example.org     # or: ./new-group.sh main ip   (named by the IP address)
```

The panel needs at least one server to manage, so after `--server-name none` the first `new-group.sh` also starts it.
Servers can federate: allow them in the panel's Federation page (or `mx.py connect NAME SERVER`), also with servers on other
nodes. On a node that's already set up, the installer upgrades it instead: it backs up `/opt/matrix`'s files to
`/root/matrix-node-backup-<time>.tgz` and keeps every key, account and server.

**Making a release:** raise the version, build the Android app, then `release/build.sh X.Y.Z`. Only `build.sh` and
`deploy.sh` are in git; the rest of `release/` stays on this computer.

**Deploying over SSH from here:** `release/deploy.sh [--server svr15] [--skip-tests] [--version X.Y.Z] [-- OPTIONS]`
builds the installer from this working tree (or takes a released one with `--version`), uploads it and runs it as
root, passing the options after `--`. It signs in with the SSH tools in `$DEPLOY_TOOLS` (default
`/work/tools/deploy`), and the operator password line is removed on the server so it isn't printed here.
