#!/usr/bin/env bash
GW=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
PORT=${PORT:-1080}
pkill -f "ssh -D ${GW}:${PORT}" 2>/dev/null && echo stopped || echo "not running"
