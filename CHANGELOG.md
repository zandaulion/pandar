# Changelog

All notable changes are listed here. The project follows [Semantic Versioning](https://semver.org).

## 0.4.3 (2026-12-16)

### Added

- **Remind me of an unchanged deal after … days**, an optional setting on each Auto-buy product
  (`repeat_after_days`, 1–365). Alerts still come once per deal; with a number here, a deal that is still on is
  announced again after that many days, marked "Reminder: unchanged since …". It applies to voucher, resealed,
  Wishlist-at-your-price and Alert me alerts. Left empty, nothing changes.

### Changed

- **Hide** now also stops a product's category alerts: hiding means not interested. The product is still scanned
  and its price history kept, so **Show again** brings the alerts back. Auto-buy products keep their own alerts.

## 0.4.2 (2026-12-15)

### Changed

- **Buy** on a Wishlist or Paused card opens the form ("Start buying") with the status preset to hourly checks, or
  the product's own pace, so the pace, mode and limits are visible before anything changes. It used to switch to
  every-30-seconds checks with the mode hidden on the card. **Stop buying** is still one tap.

## 0.4.1 (2026-12-10)

### Fixed

- Products on a Buy status lost their current price when it was above the limit, so their card showed no price or
  bar.
- Cards said "✓ At your price" while the unit price was above its limit. The badge and chip now need every limit
  met, the chip shows how far above the unit limit a product is, and the bar follows the tighter limit.

## 0.4.0 (2026-12-10)

### Added

- A price limit per unit (capsule, wash, kilogram… as eMAG shows it), alongside the total price limit; both must be met.
- Voucher-aware alerts: with **Check vouchers** on, the check reads campaign vouchers such as "−30% over 100 lei"
  from the product page, works out how many packs reach the threshold, and alerts when the effective price per pack
  and per unit meets your limits. Alerts only; nothing is added to the cart for a voucher. Cards show the unit price
  and each voucher's estimate.

## 0.3.0 (2026-12-10)

### Added

- `tools/screenshots.py` regenerates the documentation screenshots from the demo; the demo now shows every
  Auto-buy status.

### Changed

- The Shortlist is retired: the Auto-buy Wishlist does the same and more, on every device. Explore gains an
  **In Auto-buy** filter, and a device that still has starred products is offered, once, to add them to the Wishlist.
- Wishlist and Paused products no longer need a price limit. Without one, a Wishlist product alerts when its price
  drops below every earlier reading; Buy statuses still require a limit, and **Buy all** leaves such entries alone.

### Fixed

- The **+ Auto-buy** button on Explore cards used a character the bundled font lacks.
- A Wishlist entry without a limit no longer reports its readings as "at your price".

## 0.2.1 (2026-12-08)

### Fixed

- **Hide** in Explore did nothing in 0.2.0: merging the Show more fix removed the function that saves a hidden
  product. 0.2.0 was not published as an image or release; use 0.2.1.
- The demo wrote hidden products into the real hidden list instead of its own folder.

### Added

- Browser smoke tests in CI: the demo is clicked through in Chromium (Hide and Undo, Auto-buy from Explore, tab
  switching) and any page error fails the build.

## 0.2.0 (2026-12-07, not released)

### Fixed

- **Show more products** in Explore did nothing: the dashboard container carried a `data-tab` attribute, so every
  click on the page also ran the tab switch and reset the list to 24 products.

### Added

- Hide individual products from Explore, with Undo and a **Show hidden** filter. Hidden products are stored on
  the server, so every invited device sees the same list; scans and alerts are not affected.
- A check pace per Auto-buy product: about every 30 seconds for campaigns, or every 1, 3, 6 or 12 hours for passive
  monitoring that still adds to the cart (or prepares the order) and notifies at your price.
- An **Auto-buy** button on Explore cards that opens the Auto-buy form pre-filled with the product, add-to-cart mode
  and an hourly pace, or the existing entry when the product is already in Auto-buy.

### Changed

- The Auto-buy form has one **Status** (Buy · campaign, Buy every 1–12 hours, Wishlist, Paused) instead of the Armed,
  pace and wishlist controls; **Arm all** / **Disarm all** are now **Buy all** / **Wishlist all**. Saved products keep
  their behaviour.

## 0.1.0 (2026-12-07)

First public release.

### Added

- Hourly category watches with listing and product-page checks, budgets, seller, stock and product filters,
  and alerts on price drops through ntfy.
- A saved, signed-in browser in a locked-down container, with a private Tailscale page for solving
  challenges and confirming orders.
- Auto-buy: alert, add-to-cart and confirm-to-order modes, with cart and checkout verification, a one-time
  confirmation token, a daily cart limit and a pause switch.
- Wishlist checks every six hours for products that are not armed, and **Arm all** / **Disarm all**.
- Resealed (Resigilate) offer alerts with their own price limit.
- Price history for every product and seller.
- The Pândar phone app: Explore, Shortlist, Categories, Auto-buy and Health, with light and dark themes and
  layouts for phones, tablets and laptops.
- `pandar-web --demo` with made-up data, and `pandar-web --invite` for device invitations.
- A container image for amd64 and arm64 (`ghcr.io/zandaulion/pandar`) and a Compose stack with a Tailscale
  sidecar; `pandar schedule` replaces the systemd timer there.
- A setup runbook for AI coding agents (`docs/AGENT-SETUP.md`).

### Changed

- The ntfy token is optional, for public ntfy.sh topics.
