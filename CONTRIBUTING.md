# Contributing

Thanks for helping. Pândar is a small project with one maintainer, so issues and focused pull requests work
best.

## Getting started

```sh
uv sync
uv run python -m unittest discover -s tests
uv run pandar-web --demo
```

The demo serves made-up data; nothing in the test suite or the demo contacts eMAG.

## Ground rules

- **No CAPTCHA solving, stealth plugins, proxy rotation or other access-control evasion.** Pândar works with
  one ordinary browser at a human pace and hands challenges to its owner. Changes that weaken that will not
  be merged.
- **Buying code fails closed.** Every new buying step needs a test for the unhappy paths: changed price,
  missing button, unexpected page, a second attempt.
- **Tests use synthetic data.** Never commit real eMAG pages that were fetched while signed in, real names,
  addresses, card digits, tokens or hostnames. Use obvious fakes (`example.com`, `easybox Example 1`,
  `•••• 1111`).
- eMAG changes its pages. When a selector breaks, include a minimal synthetic fixture that reproduces the new
  markup.
- Keep the interface in both themes: use the colour tokens in `pwa/style.css`, never fixed colours.
- Interface changes: check them in the demo at phone width and in both themes, and refresh the screenshots with
  `uv run python tools/screenshots.py`.

## Pull requests

Describe what changed and why, and how you tested it (unit tests, the demo, or a run against your own
installation). CI runs the full suite on every push.
