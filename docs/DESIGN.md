# Design

Pândar is a set of small processes around one saved browser. This page explains how they fit together and
why the buying path is built the way it is.

## The saved browser

eMAG answers plain HTTP clients and fresh headless browsers with CAPTCHAs or blank pages. What works is an
ordinary headed Chromium with a persistent profile, the same browser a person would use. So exactly one
process owns that browser, `pandar-browser` (`emag_monitor/handoff.py`), and every other process asks it for
pages.

- It runs in a container with a read-only root, no capabilities, a memory limit and a port published on
  loopback only. `emag_monitor/` is mounted read-only from the checkout.
- It can send its traffic through a SOCKS tunnel to a machine on a home connection (`browser_proxy_server`).
- Its API (`/api/fetch`, `/api/step`, `/api/status`) requires the owner's Tailscale identity header, the
  expected Host and Origin, and a CSRF token from its own page. Tailscale Serve sets the identity header for
  the phone; local processes read the owner login from the private `handoff.json`.
- It handles one operation at a time.

### Challenges

When a page shows a CAPTCHA or an access check, the browser marks itself as needing attention and refuses
every further request. `pandar-relay` sends one push per incident with a link to the private page. On that
page (noVNC over a WebSocket) you take control, solve the challenge and press **Check access**. Only a
successful check makes the browser ready again; `pandar-recovery` then queues a scan. Pândar never solves a
challenge, never retries through one and never switches to another browser or route.

## Scans

- **Category watches** (`pandar hourly-scan`, started by a systemd timer at the top of each hour) read the
  filtered listing pages, record every card price, and open a product page only when its listing price or
  title changed, when it was never checked, or every six hours. Product pages are judged by their structured
  data: new, in stock, in RON, an allowed seller, within budget and matching the watch's filters. An alert is
  sent once per offer and again only at a lower price.
- **Armed products** (`pandar sprint`, a long-running service; the app's *Buy* statuses) are read about every 30 seconds (±20%) while
  their arming window is open, or every `interval_minutes` (60 to 1440) when they have a slow pace; a slow-paced
  product goes through the same checks and actions. Products outside their window, or not armed, are read every
  `buy.slow_check_hours` (default 6) when `slow_check` is on, and only alert. Slow-paced and wishlist products are
  read one per pass.
- **Resealed offers** are not in the structured data. They are read from the page's *Resigilate* panel, one
  per grade.

- **Unit prices and vouchers.** The unit price ("Preț/capsulă") is in the server-rendered page. Campaign vouchers
  are not: the page's scripts fill them in, so a product with `vouchers` is read through the saved browser's
  read-only `read_promotions` step, which waits for the voucher box and returns its text with the page. From
  "−30% over 100 lei" Pândar works out the packs needed to pass the threshold (at most six) and the effective price
  per pack and per unit; when that meets `max_price_ron` and `max_unit_price_ron`, it alerts. Vouchers never trigger
  the cart: their real conditions (caps, one-time use, Genius) are not all on the page.

- **Alerts come once per deal.** An alert is repeated only when the price (or the per-pack price after a voucher)
  drops below the one already announced. With `repeat_after_days`, a deal that is still on is announced again after
  that many days, marked "Reminder: unchanged since …", and the count starts over. It covers voucher, resealed,
  Wishlist-at-your-price and Alert me alerts; "new low" alerts only exist when the price changes, so they never repeat.

Every reading goes into `price_history`, including rejected offers, so the history shows what was actually
seen. The fast loop writes a row only when a price or stock changes, or hourly.

## Buying

The buying steps live in `emag_monitor/checkout.py`. The browser reloads that module on every buying request,
so a selector fix applies without restarting the browser (and without solving a new challenge). The browser
keeps the rules that must not change with a reload: the `purchases_enabled` switch, "validated and idle",
one operation at a time, and handing the browser to the owner on any unexpected page.

### Add to cart

1. Open the product page and choose the one offer for this product code: new, in stock, RON, an allowed
   seller, at or under the limit. Several matching offers mean no click.
2. Check that the displayed price equals the structured price and that exactly one add-to-cart button exists,
   carrying the offer id.
3. Click once and wait for eMAG's add-to-cart request.
4. Open the cart and wait until the product appears there.

Each step saves a screenshot. A target is added at most once per arming (a new window or price limit re-arms
it), and `buy.max_carts_per_day` caps cart additions across targets. A failed attempt sends one alert; the
target then only alerts.

### Confirm to order

After the cart step:

1. **Cart check:** exactly one cart line, this product, quantity 1, an allowed seller, product cost within the
   limit.
2. **Checkout check, without clicking:** the selected delivery method, pickup point, payment method and card
   (last four digits) must match the private `checkout` expectations, and delivery plus fees must stay within
   `max_extra_ron`.
3. A one-time token, valid 15 minutes, is kept in the browser's memory and sent in a **Place order** push that
   opens the private page.
4. **Place order** (with a confirmation prompt) consumes the token, runs both checks again, requires the same
   total, clicks the order button once and waits up to three minutes for eMAG's confirmation, which allows
   time for 3-D Secure approval in a banking app. An unrecognised result is reported as unclear, never as
   success.

Fully automatic ordering is not implemented.

## The phone app

`pandar-web` serves the PWA and its API on loopback, for a reverse proxy or Tailscale Serve in front. Devices
are invited with a one-time code (`pandar-web --invite`, or the shared admin API) and keep a hashed device
token. Category and auto-buy edits go to private JSON files through the same validation the monitor uses,
with a file lock, a revision check against concurrent edits and atomic writes. The price database is opened
read-only.

Each Auto-buy product has one status in the app, stored as three fields: **Buy · campaign** (`enabled`, no
`interval_minutes`), **Buy** every 1 to 12 hours (`enabled` with `interval_minutes`), **Wishlist** (not enabled,
`slow_check`) and **Paused** (neither). Buy statuses need `max_price_ron`; a Wishlist entry without one alerts on
new lows. Products hidden from Explore are kept in `web/hidden.json`, shared by every invited device and ignored
by scans and alerts.

The interface uses colour tokens with light and dark values, follows the device theme with a manual
override, and switches between a bottom tab bar, top tabs and a sidebar by screen width.

## Files

| File | Holds |
|---|---|
| `watchlist.json` | Your configuration: categories, budgets, schedule, ntfy settings (start from `watchlist.example.json`) |
| `~/.local/state/emag-monitor/prices.sqlite3` | Price history, alert state, detail-check schedule, buy events, wishlist checks |
| `~/.local/state/emag-monitor/buy-targets.json` | Armed and wishlist products, checkout expectations, the pause switch |
| `~/.local/state/emag-monitor/web/categories.json` | Category edits made in the app |
| `~/.local/state/emag-monitor/handoff/` | The browser profile, its state and purchase screenshots |
| `~/.config/emag-monitor/handoff.json` | The private browser page's origin, owner and options |
| `~/.config/emag-monitor/ntfy.env` | ntfy server, topic and token |

None of these belong in the repository.
