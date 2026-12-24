#!/usr/bin/env bash
# Self-heal for an unattended home server: if PostPilot's worker or beat has stopped ticking
# (heartbeat older than 3 minutes, as /health/ready reports), restart just those two containers.
# Never touches the database or posts. Run as root from cron every 5 minutes (see SETUP.md):
#   */5 * * * * cd /home/duckarmy5678/drhome-slides/postpilot && deploy/watchdog.sh >> /var/log/postpilot-watchdog.log 2>&1
set -uo pipefail
cd "$(dirname "$0")/.."

URL="${HEALTH_URL:-http://127.0.0.1:8080/health/ready}"
COMPOSE=(docker compose -f docker-compose.yml -f deploy/docker-compose.home.yml)
STAMP=/tmp/postpilot-watchdog.last
MIN_GAP_S=600   # never restart more than once per 10 minutes

body=$(curl -s -m 20 "$URL" || true)
[ -z "$body" ] && exit 0   # API itself not answering: that is not a worker problem, do nothing

stale=$(printf '%s' "$body" | python3 -c '
import json, sys
try:
    c = json.load(sys.stdin).get("checks", {})
except Exception:
    sys.exit(0)
bad = [k for k in ("worker", "beat") if k in c and not c[k].get("ok")]
print(",".join(bad))
')
[ -z "$stale" ] && exit 0

now=$(date +%s)
last=$(cat "$STAMP" 2>/dev/null || echo 0)
if [ $((now - last)) -lt "$MIN_GAP_S" ]; then exit 0; fi
echo "$now" > "$STAMP"

echo "$(date -Is) stale: $stale; restarting worker and beat"
"${COMPOSE[@]}" restart worker beat
