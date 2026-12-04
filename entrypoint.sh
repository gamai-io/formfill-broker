#!/bin/sh
set -e
mkdir -p /home/pw/.config/chromium "/home/pw/.config/chromium/Crash Reports" /home/pw/profile /home/pw/.cache
socat TCP-LISTEN:9222,fork,reuseaddr TCP:127.0.0.1:9223 &
PROXY_ARGS=""
if [ -n "$FF_PROXY" ]; then PROXY_ARGS="--proxy-server=$FF_PROXY"; fi
exec chromium --headless=new --no-sandbox --disable-gpu --disable-dev-shm-usage \
  --disable-breakpad --crash-dumps-dir=/tmp --remote-debugging-address=127.0.0.1 --remote-debugging-port=9223 \
  --user-data-dir=/home/pw/profile --no-first-run --no-default-browser-check \
  --disable-blink-features=AutomationControlled --window-size=1366,900 \
  $PROXY_ARGS about:blank
