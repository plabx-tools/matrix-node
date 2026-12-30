# matrix-panel

An internal web panel for running a private Matrix (Synapse) server: invites and the sign-up lock, users, rooms,
reports, announcements, media, user tracking, Matrix spec and Synapse version tracking, and federation. Built for
the PeerChat servers. **For admins only: never expose it to the internet.**

- One small Python program. **Standard library only**: no packages to install, nothing fetched by the page.
- Talks to Synapse's Admin API with the signed-in admin's own token. The token stays on the server and never reaches the browser.
- Keeps its own small SQLite database for what Synapse doesn't: daily snapshots, version history, the federation history, invite notes and the activity log. Never message content or passwords.

## What it does

| Page | |
|---|---|
| Overview | People, weekly activity, rooms, sign-up state, media stored, disk space, and notices such as security updates and unreachable servers. |
| Sign-up & invites | Open or **lock** sign-up. Make invites (1–500 uses, 1–365 days, with a private note), shown as a printable QR card for PeerChat. Cancel invites. While locked, a watchdog removes any invite within 30 seconds, including one made from the PeerChat app. |
| Users | Search; per person: make or remove admin, lock, suspend, reset password, deactivate (type the ID to confirm), devices, rooms and storage; create an account by hand. |
| Rooms | Member counts and encryption (never content); block or delete. |
| Reports | Reported messages: reporter, author, reason; dismiss. |
| Announcements | A server notice to everyone or one person. Needs `server_notices` set up in `homeserver.yaml`. |
| Media | Storage by person, quarantine a person's uploads, delete media unused for 30+ days. |
| User tracking | Daily snapshots charted: people and active day/week/month, new sign-ups, storage. |
| Specs & versions | Spec versions, room versions and unstable features this server supports; the latest Synapse and Matrix spec from GitHub; Synapse security advisories marked "update needed" when this server is older than the fix; a history of changes. |
| Federation | Whether it's on, a self-check (HTTPS and certificate, `.well-known`, signing keys, the federation port when on), and every server that connected: software, version, failures, **Retry now**. |
| Activity log | Everything done in the panel, by whom and when. |

Not yet (phase 2): editing `homeserver.yaml` from the panel (blocking servers, upload limits), refused federation
attempts from the Synapse log, and two-factor sign-in. Synapse's API doesn't record which invite each person
used, so "who brought whom" isn't available. The invite notes stand in for it.

## Running it

Next to Synapse with Docker: see `compose.example.yaml`. The port is published on the server's **localhost only**.
From your computer:

```sh
ssh -L 8090:localhost:8090 you@your-server
# then open http://localhost:8090 and sign in with a Matrix admin account
```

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
| `PANEL_FEDERATION_ENABLED` | `false` | Match your `homeserver.yaml`. |
| `PANEL_PUBLIC_HOST` | the server name | The host phones connect to, for the self-check. |
| `PANEL_SESSION_HOURS` | `8` | The longest a sign-in lasts. It also ends after an hour idle. |

## Security

- Only Synapse **server admins** can sign in. A failed sign-in slows the next attempt.
- The session cookie is `HttpOnly` and `SameSite=Strict`. Every change needs the page's own header and a matching origin.
- A strict Content-Security-Policy: no inline scripts or styles, nothing loaded from elsewhere, no framing.
- Dangerous actions ask first. Deactivating, deleting rooms and deleting media make you type to confirm, and everything is logged.
- You can't lock, suspend, deactivate or remove admin from your own account.

## Development

```sh
python3 -m unittest discover -s tests -t .   # end-to-end tests against a pretend Synapse
python3 -m tests.demo                         # the panel with made-up data at http://127.0.0.1:8091 (admin / correct horse)
```

The QR code encoder (`panel/qr.py`) follows the structure of Project Nayuki's MIT-licensed qrcodegen, rewritten. It was
checked by decoding its output with ZXing.
