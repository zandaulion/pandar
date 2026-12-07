# Notes for AI coding agents

These rules apply to any agent working on this repository or deploying it for someone.

## Never

- Solve, bypass or automate CAPTCHAs or access checks, add stealth plugins, rotate proxies or fetch eMAG
  with a second browser or HTTP client. Challenges go to the owner through the private page.
- Place an order, change `purchases_enabled`, arm a product in cart or confirm mode, or change checkout
  expectations unless the owner asked for that specific change.
- Commit or print tokens, `ntfy.env`, `handoff.json`, `watchlist.json`, `buy-targets.json`, databases, the
  browser profile, purchase screenshots or pages fetched while signed in.

## Working on the code

- `uv sync`, then `uv run python -m unittest discover -s tests`. The suite must pass without network access.
- Try interface changes with `uv run pandar-web --demo` and check them in both themes and at phone width.
- Buying steps live in `emag_monitor/checkout.py`; the running browser reloads that module on each buying
  request. Changes to other browser code (`emag_monitor/handoff.py`, `emag_monitor/__main__.py`) need
  `deployment/recreate-browser.sh`, which restarts the browser and requires the owner to check access again.
  Batch such changes and tell the owner before restarting.

## Deploying for someone

Follow the runbook in [docs/AGENT-SETUP.md](docs/AGENT-SETUP.md): checks, downloads, the exact files to fill in,
verification after each step, and a troubleshooting table. Ask the owner to do the steps only they can:
creating Tailscale and ntfy accounts, signing in to eMAG, solving challenges, and saving card details in their
eMAG account.
