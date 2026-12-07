# Security policy

Pândar runs a browser signed in to the owner's eMAG account, can add products to that account's cart and,
after the owner's confirmation, place orders with a saved card. Please report vulnerabilities privately, so
that running installations can be fixed before details become public.

## Reporting

- Preferred: GitHub **Security → Report a vulnerability** on this repository.
- Alternatively, contact the maintainer through the address on their GitHub profile.
- Do not open public issues for security problems, and do not test against installations you do not operate.

Include what you found, how to reproduce it and the impact you see. You will get an acknowledgement within a
few days, and a fix or mitigation plan as soon as one exists.

## What is in scope

- Anything that lets someone other than the owner reach the private browser page, take control of the
  browser, run a buying step or place an order.
- Bypasses of the buying checks: an order with a different product, quantity, seller, delivery, card or
  total than the owner confirmed, or a second order from one confirmation.
- Access to the phone app or its API without a valid device invitation, and cross-site requests that change
  categories or auto-buy settings.
- Leaks of tokens, the eMAG session, delivery details or price history through logs, responses or files
  with loose permissions.

## How the design limits damage

- The browser's API listens on loopback only and requires the owner's Tailscale identity, the expected
  Host and Origin, and a CSRF token. The private page is meant to be published with Tailscale Serve, never
  with Funnel or a public proxy.
- Buying is off unless `purchases_enabled` is set. Orders need a one-time, 15-minute token delivered to the
  owner's phone and are re-verified before the click.
- The phone app stores only hashed device tokens; admin endpoints need a separate secret and should be
  blocked at any public proxy.
- Private settings, tokens, the browser profile and databases live outside the checkout, with mode 0600.

## Supported versions

Fixes go into the latest release only.
