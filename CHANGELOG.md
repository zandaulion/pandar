# Changelog

All notable changes are listed here. The project follows [Semantic Versioning](https://semver.org).

## Unreleased

### Fixed

- **Show more products** in Explore did nothing: the dashboard container carried a `data-tab` attribute, so every
  click on the page also ran the tab switch and reset the list to 24 products.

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
