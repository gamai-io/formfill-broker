#!/usr/bin/env bash
# Remove one browser slot container. Slot 0 is guarded (broker default slot).
set -euo pipefail

PREFIX="ff-slot"

usage() {
  echo "usage: $0 <N>   (set FF_ALLOW_SLOT0=1 to allow N=0)" >&2
  exit 2
}

[ $# -eq 1 ] || usage
RAW="$1"
case "$RAW" in
  ''|*[!0-9]*) echo "slot must be a non-negative integer: $RAW" >&2; exit 2 ;;
esac
SLOT=$((10#$RAW))
NAME="${PREFIX}${SLOT}"

if [ "$SLOT" -eq 0 ] && [ "${FF_ALLOW_SLOT0:-0}" != "1" ]; then
  echo "refusing to remove ${NAME}: slot 0 is the broker default (FF_ALLOW_SLOT0=1 to override)" >&2
  exit 1
fi

if ! docker inspect "$NAME" >/dev/null 2>&1; then
  echo "slot ${SLOT}: ${NAME} not present"
  exit 0
fi

docker rm -f "$NAME" >/dev/null
echo "slot ${SLOT}: ${NAME} removed"
