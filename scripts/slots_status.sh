#!/usr/bin/env bash
# Show slot containers and their CDP endpoints.
set -euo pipefail

BASE="${FF_SLOT_BASE_PORT:-9330}"
echo "== containers =="
docker ps -a --filter "name=^ff-slot" \
  --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
echo
echo "== slots =="
IFS=',' read -ra _slots <<< "${FF_SLOTS:-0,1,2}"
for s in "${_slots[@]}"; do
  s="${s// /}"
  [ -z "$s" ] && continue
  port=$((BASE + 10#$s))
  cmp=$(docker inspect -f '{{if .State.Running}}running{{else}}stopped{{end}}' "ff-slot${s}" 2>/dev/null || echo missing)
  ver=$(curl -fsS -m 3 "http://127.0.0.1:${port}/json/version" 2>/dev/null | jq -r '.Browser // empty' || true)
  if [ -n "$ver" ]; then
    printf 'slot %s  port %s  docker %-8s  cdp http://127.0.0.1:%s  %s\n' \
      "$s" "$port" "$cmp" "$port" "$ver"
  else
    printf 'slot %s  port %s  docker %-8s  cdp http://127.0.0.1:%s  DOWN\n' \
      "$s" "$port" "$cmp" "$port"
  fi
done
