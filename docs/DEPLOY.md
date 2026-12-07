# Deploying Pândar

There are two ways to run Pândar on an always-on machine:

- **[With Compose](#with-compose)**: one image, one `compose.yaml`, Tailscale included. The easiest start.
- **[With systemd and Podman](#with-systemd-and-podman)**: services on the host, for people who already run
  Tailscale and a reverse proxy there.

Both need an [ntfy](https://ntfy.sh) topic for alerts and a [Tailscale](https://tailscale.com) account; your
phone must be on the same tailnet.

An AI coding agent can follow [AGENT-SETUP.md](AGENT-SETUP.md), a step-by-step version of the Compose path with
checks after every step.

## With Compose

Works with Docker Compose and Podman Compose, on amd64 and arm64.

```sh
git clone https://github.com/zandaulion/pandar && cd pandar
cp .env.example .env
mkdir -p compose/config
cp compose/config.example/* compose/config/
cp watchlist.example.json compose/config/watchlist.json
```

1. **`.env`**: create a Tailscale auth key (admin console → Settings → Keys; reusable is not needed) for
   `TS_AUTHKEY`, choose the machine name `TS_HOSTNAME` (default `pandar`) and set `PANDAR_HOST` to its full
   tailnet name, for example `pandar.your-tailnet.ts.net`. Fill `PRICE_WATCH_ADMIN_TOKEN` with
   `openssl rand -hex 32`.
2. **`compose/config/handoff.json`**: set `origin` to `https://<PANDAR_HOST>:8447` and `owner_login` to your
   Tailscale login. Leave the paths as they are.
3. **`compose/config/ntfy.env`**: your ntfy server, topic and token.
4. **`compose/config/watchlist.json`**: your categories and budgets.

The containers run as uid 1000; the files in `compose/config` must be readable by it.

```sh
docker compose up -d
docker compose exec web pandar-web --invite "My phone"
```

Then, on your phone:

- **`https://<PANDAR_HOST>:8447`** is the private browser page. Open the remote browser, sign in to eMAG if
  you want cart or confirm mode, then **End control → Load eMAG once → Check access**.
- **`https://<PANDAR_HOST>`** is the app. Enter the invitation code and install it from the browser menu.

Nothing is published on the host's own network: both addresses exist only on your tailnet, through Tailscale
Serve inside the stack ([`compose/serve.json`](../compose/serve.json)). Your data lives in the `pandar-data`
volume.

Update with `docker compose pull && docker compose up -d`; pin a version with `PANDAR_VERSION` in `.env`.
To enable buying, set `"purchases_enabled": true` in `handoff.json`, run `docker compose restart browser` and
check access again. The **Health** tab cannot see service states in this setup; check them with
`docker compose ps`.

## With systemd and Podman

This sets up Pândar with systemd user services and Podman. It assumes a checkout in a directory of your choice
(`~/pandar` below) and a user account that stays logged in through lingering.

### 1. Install

```sh
git clone https://github.com/zandaulion/pandar ~/pandar
cd ~/pandar
uv sync
cp watchlist.example.json watchlist.json
```

Edit `watchlist.json`: keep the categories you want under `watches`, with their `category_urls` (filtered
eMAG category links ending in `/c`) and `max_price_ron`. The **Categories** tab can edit them later.

### 2. Alerts

Create a topic on [ntfy.sh](https://ntfy.sh) or your own ntfy server, and an access token that can publish
to it. Then:

```sh
mkdir -p ~/.config/emag-monitor && chmod 700 ~/.config/emag-monitor
cat > ~/.config/emag-monitor/ntfy.env <<'ENV'
EMAG_NTFY_SERVER=https://ntfy.example.com
EMAG_NTFY_TOPIC=your-topic
EMAG_NTFY_TOKEN=tk_your_token
ENV
chmod 600 ~/.config/emag-monitor/ntfy.env
set -a; . ~/.config/emag-monitor/ntfy.env; set +a
uv run pandar test-notification
```

Subscribe to the topic in the ntfy app on your phone. Tokens can expire: note the date.

### 3. The saved browser

The browser's private page must be reachable from your phone only, over HTTPS, with your Tailscale identity.

1. Pick a free Tailscale Serve port (8447 below) and write `~/.config/emag-monitor/handoff.json` from
   [`deployment/handoff.example.json`](../deployment/handoff.example.json):
   - `origin`: `https://<your-server>.<your-tailnet>.ts.net:8447`
   - `owner_login`: your Tailscale login, as Tailscale Serve reports it
   - `product_url`: any eMAG product page, used by **Load eMAG once**
   - `host_state_directory`: the absolute path of `~/.local/state/emag-monitor/handoff`
   - `purchases_enabled`: `false` until you want cart or confirm mode
2. Create the container: `deployment/recreate-browser.sh`. It pulls the published image (pin one with
   `PANDAR_IMAGE=ghcr.io/zandaulion/pandar:0.2.1`) and publishes the gateway on `127.0.0.1:8117` only.
3. Publish it on your tailnet: `tailscale serve --bg --https=8447 http://127.0.0.1:8117`. Keep Funnel off.
   Your tailnet policy must let your phone reach that port.

### Optional: a home connection

eMAG is friendlier to home connections than to cloud addresses. If a machine at home is reachable over SSH,
the browser can send its traffic through it:

```sh
echo 'EMAG_EGRESS_SSH_HOST=home-machine' > ~/.config/emag-monitor/egress.env   # an SSH host alias
chmod 600 ~/.config/emag-monitor/egress.env
```

and add `"browser_proxy_server": "socks5://10.0.2.2:1081"` to `handoff.json`. `deployment/install.sh` then
adds the tunnel (`pandar-egress.service`) before the browser starts.

### 4. Services

```sh
deployment/install.sh
```

This installs and starts:

| Unit | Does |
|---|---|
| `pandar-browser.service` | The saved browser container |
| `pandar-relay.service` | Sends "the browser needs you" and recovery pushes |
| `pandar-recovery.service` | Queues a scan after you pass a challenge |
| `pandar-hourly.timer` | Category scans at the top of every hour |
| `pandar-sprint.service` | Auto-buy checks (campaign every ~30 s, passive every 1–12 h) and wishlist checks every 6 h |
| `pandar-web.service` | The phone app on `127.0.0.1:8787` |
| `pandar-unit-status.service` | Service states for the app's Health tab |

Check them with `systemctl --user list-units 'pandar*'` and `journalctl --user -u pandar-sprint -n 50`.

### 5. First access check

Open the private page (`https://<your-server>.<your-tailnet>.ts.net:8447`) on your phone:

1. **Open remote browser**. Sign in to your eMAG account if you want cart or confirm mode; save your delivery
   address and card in the account.
2. **End control**, **Load eMAG once**, **Check access**. The result must read *Access test passed*.

Scans start on the next hour; the first scan of a category records a baseline. Whenever eMAG shows a
challenge, you get a push with a link back to this page.

### 6. The phone app

`pandar-web.service` reads `~/.config/emag-monitor/web.env`; `deployment/install-web.py` creates it with a
random admin token. Put HTTPS in front of `127.0.0.1:8787`, for example on your tailnet:

```sh
tailscale serve --bg --https=443 http://127.0.0.1:8787
```

or behind your own reverse proxy (forward the original `Host` and `X-Forwarded-Proto`, block `/api/admin`).
Then invite each device:

```sh
uv run pandar-web --invite "My phone"
```

Open the app address on the phone, enter the code and install the app from the browser menu.

### 7. Buying

1. In **Auto-buy → Checkout must match**, set your delivery method, pickup point, payment method and card's
   last four digits.
2. Set `"purchases_enabled": true` in `handoff.json` and run `deployment/recreate-browser.sh`, then check access
   again.
3. Try cart mode on a cheap product first, then confirm mode, and keep your eMAG cart empty while products
   are buying.

### Updating

```sh
cd ~/pandar && git pull && uv sync && deployment/install.sh
```

Changes to `emag_monitor/checkout.py` and the private page apply without a browser restart. Changes to
other browser code need `deployment/recreate-browser.sh` and a new access check.

### Removing

```sh
systemctl --user disable --now pandar-hourly.timer pandar-sprint.service pandar-web.service \
  pandar-recovery.service pandar-relay.service pandar-unit-status.service pandar-browser.service
podman rm pandar-browser
tailscale serve --https=8447 off
```

Your data stays in `~/.local/state/emag-monitor` and your settings in `~/.config/emag-monitor` until you delete
them.
