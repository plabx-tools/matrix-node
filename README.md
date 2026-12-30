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
| Sign-up & invites | Sign-up **starts locked**: nobody can join a new server until you open it. Make one invite per person (1 use, a few days, a private note saying who it's for), shown as a printable QR card for PeerChat. When someone joins, the panel matches their account to the invite they used ("Joined as"), and by default **locks sign-up again** once no invites are left. Cancel invites. While locked, a watchdog removes any invite within 30 seconds, including one made from the PeerChat app. The Overview warns in red if Synapse would let anyone sign up without an invite. |
| Users | Search; per person: make or remove admin, reset password, devices, rooms and storage; create an account by hand. **Not following the rules?** Mute (can read, can't post; needs `msc3823_account_suspension`), Ban (locked out until you unban; nothing deleted), or **Remove from the network**: signed out at once, optionally every message and uploaded file deleted, then the account is closed and erased and the username can never be reused (type the ID to confirm). |
| Rooms | Member counts and encryption (never content); block or delete. The Overview warns about any room that isn't end-to-end encrypted. |
| Reports | Reported messages: reporter, author, reason; dismiss. |
| Announcements | A server notice to everyone or one person. Needs `server_notices` set up in `homeserver.yaml`. |
| Media | Storage by person, quarantine a person's uploads, delete media unused for 30+ days. |
| Calls | Voice and video call setup checks with fix hints, calls happening now (people per call, how long each has run), and the busiest moment of each day. See [Calls](#calls). |
| User tracking | Daily snapshots charted: people and active day/week/month, new sign-ups, storage, and call peaks. |
| Specs & versions | Spec versions, room versions and unstable features this server supports; the latest Synapse and Matrix spec from GitHub; Synapse security advisories marked "update needed" when this server is older than the fix; a history of changes. |
| Federation | Whether it's on, a self-check (HTTPS and certificate, `.well-known`, signing keys, the federation port when on), and every server that connected: software, version, failures, **Retry now**. |
| Activity log | Everything done in the panel, by whom and when. |

Not yet (phase 2): editing `homeserver.yaml` from the panel (blocking servers, upload limits), refused federation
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
| `PANEL_CALLS_ENABLED`, `PANEL_LIVEKIT_*`, `PANEL_RTC_JWT_URL` | | For voice and video calls: see [Calls](#calls). |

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

- Only Synapse **server admins** can sign in. A failed sign-in slows the next attempt.
- The session cookie is `HttpOnly` and `SameSite=Strict`. Every change needs the page's own header and a matching origin.
- A strict Content-Security-Policy: no inline scripts or styles, nothing loaded from elsewhere, no framing.
- Dangerous actions ask first. Deactivating, deleting rooms and deleting media make you type to confirm, and everything is logged.
- You can't ban, mute, remove or remove admin from your own account.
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
