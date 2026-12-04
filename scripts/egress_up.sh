#!/usr/bin/env bash
# Egress via an SSH SOCKS5 tunnel on the Docker bridge gateway.
# FF_EGRESS_HOST is required: user@host of the machine that should carry
# the browser traffic, e.g. FF_EGRESS_HOST=user@egress-host.example bash ...
set -euo pipefail
if [ -z "${FF_EGRESS_HOST:-}" ]; then
  echo "FF_EGRESS_HOST is not set (expected user@host of the egress machine)" >&2
  exit 2
fi
GW=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
PORT=${PORT:-1080}
pkill -f "ssh -D ${GW}:${PORT}" 2>/dev/null || true
ssh -f -N -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=20 -o ExitOnForwardFailure=yes \
    -D "${GW}:${PORT}" "$FF_EGRESS_HOST"
echo "socks5 ${GW}:${PORT} -> ${FF_EGRESS_HOST}"
