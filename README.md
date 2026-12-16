# Pândar

[![Tests](https://github.com/zandaulion/pandar/actions/workflows/tests.yml/badge.svg)](https://github.com/zandaulion/pandar/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Pândar** (Romanian for *lookout*) keeps watch over [eMAG.ro](https://www.emag.ro) prices for you. It
runs on your own server, reads eMAG through one ordinary, signed-in browser, and tells your phone
when something you want reaches your price. It answers three questions:

1. **Is anything in these categories worth buying?** Hourly scans of filtered eMAG categories, with
   rules for budget, seller, stock and product details, and alerts for real price drops.
2. **What has this product actually cost?** A price history of every reading, so a "discount" can
   be checked against what the product cost last week.
3. **Can I get it the moment it drops?** Arm a product with your price: it is checked about every
   30 seconds, added to your cart, and, if you want, taken through checkout so that one tap on your
   phone places the order.

It comes with an installable phone app (a PWA, for invited devices only) with a light and a dark
theme, and alerts through [ntfy](https://ntfy.sh).

> Pândar is an independent project. It is not affiliated with, endorsed by or supported by eMAG.

## What it does

- **Category watches.** Paste a filtered eMAG category link and a budget. Every hour Pândar reads the
  listing pages, checks product pages that changed, and alerts you once per price drop.
- **Auto-buy.** For a product you name, choose what happens at your price:
  - **Alert me**: an urgent push.
  - **Add to my cart**: the product is put in your eMAG cart; the push opens the eMAG app to pay.
  - **Cart + confirm the order**: the cart and checkout are verified (only this product, delivery,
    pickup point, card, fees, total), then a **Place order** push opens a private page where one tap
    places the order.
- **One status per product:** **Buy · campaign** (checked about every 30 seconds), **Buy** every 1 to 12 hours
  (passive monitoring that still adds to your cart, with a push, at your price), **Wishlist** (every six hours, alert
  only, so you know the real price before a campaign) or **Paused**. Explore cards have an **Auto-buy** button, and
  **Buy all** switches the whole list on when a campaign starts.
- **Price per unit and vouchers.** Limit a product by price per capsule, wash or kilogram as well as by total price,
  and let Pândar read campaign vouchers ("−30% over 100 lei"), work out how many packs reach the threshold, and alert
  when the effective price meets your limits.
- **Resealed offers.** eMAG's *Resigilate* offers are read from the product page and alerted with their
  own price limit.
- **Price history** for every product and seller, kept in a local SQLite file.

![Pândar on a phone and a laptop, in the dark theme](docs/screenshots/overview-dark.png)

## How buying stays safe

Buying on someone's behalf has to fail safely. Pândar:

- **never solves a CAPTCHA.** A challenge pauses every request and sends you a link to the private
  browser page, where you solve it yourself;
- uses **one browser, one request at a time**, at human pace (a campaign product every ~30 seconds,
  category pages hourly);
- checks the price, seller, stock and condition **again on the product page before every click**, and
  the cart and checkout before every order;
- adds a product to the cart **at most once per arming**, with a **daily cart limit**;
- in confirm mode, places an order only after **your tap**, on a page reachable only from your own
  devices over [Tailscale](https://tailscale.com), and only if the total is unchanged;
- refuses all buying unless `purchases_enabled` is set, and has a **Pause all buying** switch.

Automated buying may be against eMAG's terms of use, and a shop can cancel orders or restrict
accounts. Use Pândar for your own purchases, at a human pace, at your own risk.

## Try it without eMAG

```sh
git clone https://github.com/zandaulion/pandar && cd pandar
uv sync
uv run pandar-web --demo
```

Open the address it prints and enter the invitation code. The demo serves made-up products, price
history and auto-buy entries from a temporary folder; it contacts nothing.

## How it works

```text
            phone (PWA, invited devices)                 phone (Tailscale)
                      │                                         │
          ┌───────────▼──────────┐   private browser page:      │
          │  pandar-web          │   CAPTCHA, Place order  ◄─────┘
          │  dashboard + API     │                │
          └───────────┬──────────┘   ┌────────────▼─────────────┐
                      │ SQLite       │  pandar-browser          │──► eMAG.ro
   pandar hourly-scan ┼───────────►  │  saved, signed-in        │   (optionally through
   pandar sprint ─────┘  loopback    │  Chromium in a container │    a home connection)
                │                    └──────────────────────────┘
                └──► ntfy ──► phone alerts
```

- `pandar-browser` owns the only browser. It runs headed Chromium with a persistent profile in a
  locked-down container, published on loopback only. Everything else asks it for pages and buying
  steps over a small authenticated API.
- `pandar hourly-scan` (a systemd timer) scans categories; `pandar sprint` checks Auto-buy and wishlist
  products.
- `pandar-web` serves the phone app and edits your private settings files.
- `pandar-relay` and `pandar-recovery` send "the browser needs you" alerts and resume scans after you
  have solved a challenge.

More detail: [docs/DESIGN.md](docs/DESIGN.md).

## What you need

- A machine that is always on, with Docker or Podman (amd64 or arm64; a small one is enough). The
  systemd setup also needs Python 3.12 and [uv](https://docs.astral.sh/uv/).
- [Tailscale](https://tailscale.com) on the server and your phone, for the private browser page.
- An [ntfy](https://ntfy.sh) topic for alerts (ntfy.sh or your own server).
- An eMAG account signed in once in the saved browser, if you want cart or confirm mode.
- Optionally, a machine on your home connection that the browser can send its traffic through.

## Setup

The full guide is in [docs/DEPLOY.md](docs/DEPLOY.md). The quickest way is Compose, which includes Tailscale:

```sh
cp .env.example .env && mkdir -p compose/config && cp compose/config.example/* compose/config/
cp watchlist.example.json compose/config/watchlist.json      # then fill in .env and compose/config
docker compose up -d
docker compose exec web pandar-web --invite "My phone"
```

Without containers for the services, with systemd and Podman:

1. `uv sync`, then copy `watchlist.example.json` to `watchlist.json` and set your categories and budgets.
2. Put your ntfy server, topic and token in `~/.config/emag-monitor/ntfy.env`.
3. Build and start the browser container, publish its page with Tailscale Serve, and open it once from
   your phone to sign in to eMAG and pass any challenge.
4. Install the systemd units from `deployment/`, start the dashboard and create a device invitation
   with `uv run pandar-web --invite "My phone"`.

## Deploying with an AI agent

An AI coding agent can do the setup for you, asking only for what it cannot do itself (your Tailscale key,
ntfy topic, eMAG sign-in). Give it this, on the machine that should run Pândar:

> Set up Pândar from https://github.com/zandaulion/pandar on this machine, following docs/AGENT-SETUP.md in that
> repository. Use the Compose path unless I say otherwise. Ask me for anything only I can provide, one step at a
> time, and do not enable buying.

The runbook is [docs/AGENT-SETUP.md](docs/AGENT-SETUP.md).

## Using it

- **Explore** shows every product seen, with price history and drops; hide what does not interest you (its category alerts stop too), add a product
  to Auto-buy from its card, and filter to **In Auto-buy**.
- **Categories** adds, edits and pauses category watches. Changes apply to the next hourly scan.
- **Auto-buy** arms products, sets the wishlist, the checkout expectations and the pause switch, and
  shows each product's last price against your limit.
- **Health** shows the browser, the connection and the last scan of each category.

The command line covers the same ground for scripting:

```sh
uv run pandar scan --watch-id my-watch --dry-run          # one scan, no alerts
uv run pandar history --product-url https://www.emag.ro/…/pd/CODE/
uv run pandar sprint --once                                # one pass over Auto-buy products, no actions
uv run pandar test-notification
```

## Development

```sh
uv sync
uv run python -m unittest discover -s tests
uv run pandar-web --demo
uv run python tools/screenshots.py      # regenerate docs/screenshots from the demo
```

The tests use fakes and synthetic pages only, never a request to eMAG. The browser smoke tests click through the
demo in Playwright's Chromium (`uv run playwright install chromium`) and are skipped without it. See
[CONTRIBUTING.md](CONTRIBUTING.md) and, for AI coding agents, [AGENTS.md](AGENTS.md).

## Credits

[Playwright](https://playwright.dev) drives the browser and [noVNC](https://novnc.com) shows it on your
phone. The update helpers come from [pwa-kit](https://github.com/zandaulion/pwa-kit). The interface uses
[Inter](https://rsms.me/inter/), under the SIL Open Font License ([pwa/fonts/OFL.txt](pwa/fonts/OFL.txt)).

## License

[MIT](LICENSE)
