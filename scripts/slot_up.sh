#!/usr/bin/env bash
# Start one isolated browser slot: ff-slot<N> with CDP on 127.0.0.1:933<N>.
# Idempotent: an existing container is started if stopped, otherwise left as is.
set -euo pipefail

BASE="${FF_SLOT_BASE_PORT:-9330}"
IMAGE="${FF_IMAGE:-ff-browser:latest}"
PROXY="${FF_PROXY:-socks5://172.17.0.1:1080}"
WAIT="${FF_SLOT_WAIT:-25}"
PREFIX="ff-slot"

usage() {
  echo "usage: $0 <N>   (N in FF_SLOTS, default 0,1,2)" >&2
  exit 2
}

[ $# -eq 1 ] || usage
RAW="$1"
case "$RAW" in
  ''|*[!0-9]*) echo "slot must be a non-negative integer: $RAW" >&2; exit 2 ;;
esac
SLOT=$((10#$RAW))
PORT=$((BASE + SLOT))
NAME="${PREFIX}${SLOT}"

ALLOWED=0
IFS=',' read -ra _slots <<< "${FF_SLOTS:-0,1,2}"
for s in "${_slots[@]}"; do
  s="${s// /}"
  [ -z "$s" ] && continue
  if [ $((10#$s)) -eq "$SLOT" ]; then ALLOWED=1; fi
done
if [ "$ALLOWED" -ne 1 ]; then
  echo "slot ${SLOT} not in pool (FF_SLOTS=${FF_SLOTS:-0,1,2})" >&2
  exit 2
fi

show() {
  docker ps -a --filter "name=^${NAME}$" \
    --format '  {{.Names}}  {{.Status}}  {{.Ports}}'
}

wait_cdp() {
  local i
  for i in $(seq 1 "$WAIT"); do
    if curl -fsS -m 2 "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
      local ver
      ver=$(curl -fsS -m 2 "http://127.0.0.1:${PORT}/json/version" 2>/dev/null | jq -r '.Browser // "unknown"')
      echo "slot ${SLOT} ready on ${PORT}: ${ver}"
      return 0
    fi
    sleep 1
  done
  echo "slot ${SLOT} started but CDP on ${PORT} not ready after ${WAIT}s" >&2
  docker logs --tail 20 "$NAME" >&2 2>/dev/null || true
  return 1
}

if docker inspect "$NAME" >/dev/null 2>&1; then
  if [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" = "true" ]; then
    echo "slot ${SLOT} already running"
  else
    echo "slot ${SLOT} exists but is stopped; starting"
    docker start "$NAME" >/dev/null
  fi
  show
  if curl -fsS -m 2 "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
    exit 0
  fi
  wait_cdp
  exit $?
fi

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "image not found: ${IMAGE}" >&2
  exit 1
fi

echo "creating ${NAME} (CDP 127.0.0.1:${PORT})"
docker run -d --name "$NAME" \
  --restart unless-stopped \
  --shm-size=1g --memory=2g --cpus=1.5 --pids-limit=512 \
  --cap-drop=ALL --security-opt no-new-privileges --read-only \
  --tmpfs /tmp:size=256m,mode=1777 \
  --tmpfs /home/pw:size=512m,mode=1777 \
  -e "FF_PROXY=${PROXY}" \
  -p "127.0.0.1:${PORT}:9222" \
  "$IMAGE" >/dev/null

show
wait_cdp
