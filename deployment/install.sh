#!/bin/sh
# Install Pândar's systemd user units from this checkout and enable the core services.
# Run after the browser container exists (deployment/recreate-browser.sh) and the private
# config files are in place (see docs/DEPLOY.md). Re-running it updates the units.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
units="$HOME/.config/systemd/user"
mkdir -p "$units"
for unit in "$root"/deployment/*.service "$root"/deployment/*.timer; do
  sed "s#@ROOT@#$root#g" "$unit" > "$units/$(basename "$unit")"
done
mkdir -p "$units/pandar-browser.service.d"
if [ -f "$HOME/.config/emag-monitor/egress.env" ]; then
  # Optional: route the browser through a home machine (see docs/DEPLOY.md).
  cp "$root/deployment/pandar-browser-egress.conf" "$units/pandar-browser.service.d/"
fi
systemctl --user daemon-reload
systemctl --user enable --now pandar-browser.service pandar-relay.service pandar-recovery.service \
  pandar-unit-status.service pandar-sprint.service pandar-web.service pandar-hourly.timer
loginctl enable-linger "$(id -un)" 2>/dev/null || echo "Enable lingering so services run without a login: loginctl enable-linger $(id -un)"
echo "Installed. Open the private browser page, check access, then invite a device: uv run pandar-web --invite \"My phone\""
