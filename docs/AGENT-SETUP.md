# Setting up Pândar with an AI agent

This is a runbook for an AI coding agent (Claude Code, Codex, Cursor and similar) that installs Pândar for a
person on a machine the agent can run commands on. A human can follow it too.

## A prompt to start with

Paste this into your agent, on the machine that should run Pândar:

> Set up Pândar from https://github.com/zandaulion/pandar on this machine, following docs/AGENT-SETUP.md in that
> repository. Use the Compose path unless I say otherwise. Ask me for anything only I can provide, one step at a
> time, and do not enable buying.

## Rules for the agent

- **Never** solve, bypass or automate a CAPTCHA or access check, add stealth tooling, rotate proxies or open eMAG
  with any other browser or HTTP client. Challenges are the person's to solve on the private page.
- **Never** set `purchases_enabled` to `true`, arm a product in cart or confirm mode, or edit checkout expectations
  unless the person asks for that specific change in this conversation.
- **Never** print, log or commit secrets: the Tailscale auth key, the ntfy token, `PRICE_WATCH_ADMIN_TOKEN`,
  invitation codes beyond telling them to the person once, or the contents of `compose/config/` and `.env`.
- Do not open eMAG pages yourself to "test". Pândar's own scans start only after the person passes the first
  access check.
- Ask before anything that changes the machine beyond this project: installing Docker, opening firewall ports,
  changing Tailscale settings for other devices.

## What only the person can provide

Ask for these when the step needs them, not all at once:

| Item | Where they get it | Step |
|---|---|---|
| A Tailscale account, with the Tailscale app on their phone | tailscale.com | 2 |
| A Tailscale auth key for this machine | Tailscale admin console → Settings → Keys → Generate auth key | 2 |
| Their Tailscale login (the email or name Tailscale shows for them) | Tailscale admin console → Users | 3 |
| An ntfy topic and, for a protected server, a token | ntfy.sh, or their own ntfy server | 3 |
| Which eMAG categories to watch, and budgets | Filtered eMAG category links ending in `/c` | 3 |
| Signing in to eMAG and passing challenges | On their phone, on the private page | 6 |

## 0. Check the machine

```sh
uname -m                                   # x86_64 or aarch64 are supported
docker compose version || podman compose version || podman-compose --version
git --version
```

Pândar needs about 2 GB of disk for the image and 1 GB of memory for the browser. If no Compose tool is
present, ask the person whether to install Docker (or Podman) before going on. With Podman on an SELinux host
(Fedora, RHEL, Oracle Linux), the `:z` mount options in `compose.yaml` already handle labelling.

Optional, to show the person the app before any setup (needs [uv](https://docs.astral.sh/uv/)):

```sh
uvx --from git+https://github.com/zandaulion/pandar pandar-web --demo
```

It serves made-up data on `http://localhost:8787` and prints an invitation code; it contacts nothing. Stop it
with Ctrl+C.

## 1. Download

```sh
git clone --depth 1 https://github.com/zandaulion/pandar ~/pandar
cd ~/pandar
docker pull ghcr.io/zandaulion/pandar:latest          # or a version, e.g. :0.2.0
```

The image is about 1.3 GB unpacked (around 550 MB to download). Pin the version the person wants with
`PANDAR_VERSION` in step 2.

## 2. `.env`

```sh
cp .env.example .env
chmod 600 .env
openssl rand -hex 32                                 # value for PRICE_WATCH_ADMIN_TOKEN
```

Fill in:

- `TS_AUTHKEY`: the auth key from the person.
- `TS_HOSTNAME`: the machine's name on their tailnet (default `pandar`; must not clash with an existing device).
- `PANDAR_HOST`: the full name, `<TS_HOSTNAME>.<their-tailnet>.ts.net`. If they do not know their tailnet name,
  start only the Tailscale container (`docker compose up -d tailscale`) and read it from
  `docker compose exec tailscale tailscale status --json` (`Self.DNSName`, without the final dot).
- `PRICE_WATCH_ADMIN_TOKEN`: the random value above.

## 3. `compose/config/`

```sh
mkdir -p compose/config
cp compose/config.example/* compose/config/
cp watchlist.example.json compose/config/watchlist.json
chmod 600 compose/config/ntfy.env
```

- **`handoff.json`**: set `origin` to `https://<PANDAR_HOST>:8447` and `owner_login` to the person's Tailscale
  login. Leave the paths, `local_url`, `bind`, `port` and `purchases_enabled: false` as they are.
- **`ntfy.env`**: `EMAG_NTFY_SERVER`, `EMAG_NTFY_TOPIC` and, if the server needs one, `EMAG_NTFY_TOKEN`. For
  ntfy.sh without a token, remove the token line and use a long, unguessable topic.
- **`watchlist.json`**: replace the example `watches` with the person's categories. Each needs a unique `id`,
  a `label`, `"enabled": true`, `category_urls` and optionally `max_price_ron`. Keep the other sections. They
  can also do this later in the app's **Categories** tab.

The containers run as uid 1000. Make sure that user can read the files: `chmod a+r compose/config/*.json`, or
`chown 1000 compose/config/*` where appropriate.

## 4. Start

```sh
docker compose up -d
docker compose ps
```

Within a minute, all six services should be `running`. Check:

```sh
docker compose logs browser   | grep -m1 "handoff ready"         # the browser started
docker compose logs scheduler | grep -m1 "Scheduler running"
docker compose logs web       | grep -m1 "Dashboard:"
docker compose exec tailscale tailscale serve status             # 443 and 8447 on the tailnet name
docker compose exec scheduler pandar test-notification --config /data/.config/emag-monitor/watchlist.json
```

Ask the person to confirm the test notification arrived on their phone.

## 5. Invite their phone

```sh
docker compose exec web pandar-web --invite "Phone"
```

Tell them the code once and the address `https://<PANDAR_HOST>`. With Tailscale on, they open it, enter the code
and install the app from the browser menu ("Add to Home screen").

## 6. First access check (the person does this)

Send them to `https://<PANDAR_HOST>:8447` and ask them to:

1. Tap **Open remote browser**.
2. If they want cart or confirm mode later, sign in to their eMAG account in that browser, and make sure a delivery
   address and card are saved in the account.
3. Tap **End control**, then **Load eMAG once**, then **Check access**. Solve any CAPTCHA that appears, themselves.
4. The page must say *Access test passed*.

Then confirm it from your side:

```sh
docker compose exec sprint python -c "from emag_monitor import handoff_client as h; print('ready:', h.ready())"
```

`ready: True` means scans run from the next hour on. Whenever eMAG challenges the browser again, the person gets a
push with a link back to this page.

## 7. Report back

Tell the person:

- the two addresses (app and private page) and that both work only with Tailscale on;
- that scans run hourly and that products can be set to buy or wishlist in the **Auto-buy** tab, or from an Explore card;
- that buying is **off** until they ask for it (docs/DEPLOY.md, "Buying");
- how to update: `cd ~/pandar && git pull && docker compose pull && docker compose up -d`.

## If something fails

| Symptom | Likely cause | Fix |
|---|---|---|
| A service restarts with `PermissionError` on `/data/.config/emag-monitor/...` | uid 1000 cannot read the file, or SELinux labelling | Fix permissions; keep the `:z` options |
| `browser` exits with "Connection closed while reading from the driver" | A stale or custom image | `docker compose pull`, then `up -d` |
| The private page answers "restricted to its owner" | `owner_login` differs from the Tailscale login | Copy the exact login from `tailscale whois` or the admin console |
| The private page answers "Unexpected host" | `origin` does not match `PANDAR_HOST` and port 8447 | Fix `handoff.json`, `docker compose restart browser` |
| The app answers 403 | `PANDAR_HOST` differs from the address used | Fix `.env`, `docker compose up -d web` |
| No pushes arrive | Wrong topic or token, or the phone is subscribed to another server | Re-run the test notification, compare `ntfy.env` with the app |
| `ready: False` after the check | The check did not pass, or a challenge came back | Ask the person to repeat step 6 |

For a setup without containers for the services (systemd and Podman), follow
[docs/DEPLOY.md](DEPLOY.md#with-systemd-and-podman) instead, with the same rules.
