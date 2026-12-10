#!/bin/sh
# Recreate the browser container with the same settings. emag_monitor is mounted
# read-only from this checkout: the gateway reloads emag_monitor/checkout.py on every
# buying request, so changes there apply without this script. Changes to any other
# module (handoff.py, __main__.py, ...) need it. The browser restarts, so access must
# be re-validated from the phone afterwards. Chromium and its profile stay unchanged.
set -eu
cd "$(dirname "$0")/.."
# PANDAR_IMAGE picks the image, e.g. PANDAR_IMAGE=ghcr.io/zandaulion/pandar:0.3.0; otherwise the current one is kept.
if podman container exists pandar-browser; then
  image=${PANDAR_IMAGE:-$(podman inspect pandar-browser --format '{{.ImageName}}')}
  systemctl --user stop pandar-browser.service 2>/dev/null || true
  podman rm pandar-browser
else
  # First install: the published image, or one built from this checkout with PANDAR_IMAGE=localhost/pandar:latest.
  image=${PANDAR_IMAGE:-ghcr.io/zandaulion/pandar:latest}
  case "$image" in
    localhost/*) podman build -t "$image" -f Dockerfile . ;;
    *) podman pull "$image" ;;
  esac
  mkdir -p "$HOME/.local/state/emag-monitor/handoff"
fi
# The image runs as uid 1000; keep-id maps your user to it, so it owns the profile on the host.
userns=--userns=keep-id:uid=1000,gid=1000
case "$image" in localhost/emag-handoff:*) userns= ;; esac  # older images run as root
podman create --name pandar-browser $userns --network slirp4netns:allow_host_loopback=true --init --read-only \
  --tmpfs /tmp:rw,size=256m --tmpfs /run:rw,size=16m --shm-size 256m --cap-drop=ALL \
  --security-opt no-new-privileges --pids-limit 512 --memory 2g --publish 127.0.0.1:8117:8080 \
  --env PYTHONDONTWRITEBYTECODE=1 \
  --volume "$HOME/.local/state/emag-monitor/handoff:/state:Z" \
  --volume "$HOME/.config/emag-monitor/handoff.json:/run/handoff.json:ro,Z" \
  --volume "$PWD/handoff:/app/handoff:ro,Z" \
  --volume "$PWD/emag_monitor:/app/emag_monitor:ro,Z" "$image" \
  python -m emag_monitor.handoff --config /run/handoff.json --display-services
systemctl --user start pandar-browser.service 2>/dev/null || echo "Start it with systemctl --user start pandar-browser.service after deployment/install.sh"
echo "pandar-browser recreated from $image with emag_monitor mounted from $PWD"
