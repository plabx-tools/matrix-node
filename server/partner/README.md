# partner.py: connect your Matrix server to one of ours

Our Matrix servers are private: each talks only to the servers it has allowed, and both sides must allow each other.
This is for the admin of the other server. Copy `partner.py` to your machine and run it as root.

## You don't have a Matrix server yet

You need an Ubuntu 24.04 or 26.04 machine, and a domain whose DNS points at it (no proxy; on Cloudflare, "DNS only").
The domain becomes part of every user ID (`@name:your.domain`), so you can't change it later.

```sh
python3 partner.py install chat.yourgroup.org
```

That installs Docker, opens only ports 22, 80 and 443, and starts Synapse, PostgreSQL and Caddy (HTTPS) in
`/opt/matrix-partner`. Sign-up needs an invite, and federation stays off until you connect a server. The admin
password is in `/opt/matrix-partner/private/admin_password`. You can run `install` again safely.

## Connecting

Each side allows the other. Here, with our server `alpha.example.org` as the example:

```sh
python3 partner.py connect alpha.example.org      # on your machine
mx.py connect alpha chat.yourgroup.org            # on our node (we run this)
```

Each command checks the other server from outside, then checks both directions. `WAIT ... refuses` means the other
side hasn't allowed you yet. Once both have run, check again with `partner.py check alpha.example.org`.

| Command | What it does |
|---|---|
| `partner.py connect SERVER` | Allows SERVER, turns federation on, restarts Synapse (about a minute) |
| `partner.py disconnect SERVER` | Stops federating with SERVER. Federation turns off when none are left |
| `partner.py check SERVER` | Only the checks. Works from any machine, even without `install` |
| `partner.py list` | The servers yours federates with |
| `partner.py invite [USES]` | Makes a sign-up invite, valid 7 days |

If Synapse won't start with a change, the script puts the old settings back.

## You already run Synapse

Skip `install`. In your `homeserver.yaml`, make sure your listener serves `federation`, and list our server:

```yaml
listeners:
  - port: 8008
    ...
    resources:
      - names: [client, federation]

federation_domain_whitelist:
  - alpha.example.org
```

If you have no `federation_domain_whitelist` yet, adding one shuts out every server that isn't on it, including
ones you federate with today, so list those too. Restart Synapse, then test with `python3 partner.py check
alpha.example.org` from any machine.

## Good to know

- Calls only work between people on the same server for now.
- People on our server can join your public rooms if they know the address, and see who's in them. Rooms made
  invite-only stay closed.
