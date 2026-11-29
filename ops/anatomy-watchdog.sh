#!/bin/bash
# =============================================================================
# Anatomy & Physiology App — Watchdog
# Runs every 5 minutes via cron.
# Checks disk space, prunes Docker, and restarts a stopped/unresponsive container.
# Log: /opt/anatomy-app-data/watchdog.log
#
# 2026-11-28: cold start now recreates the container with the SAME image and run
# config as the live container, reading all secrets from the root-only env file
# /opt/anatomy-runtime/.env (no secrets in this script).
# =============================================================================

CONTAINER="anatomy-app"
IMAGE="anatomy-app:env-20261128"          # keep in sync with the live container's image
ENV_FILE="/opt/anatomy-runtime/.env"      # root-only (600); required by the app
APP_URL="http://127.0.0.1:5003/healthz"
DATA_DIR="/opt/anatomy-app-data"
LOG="$DATA_DIR/watchdog.log"
DISK_WARN=80      # % — prune Docker images / /tmp
DISK_CRITICAL=90  # % — also vacuum any SQLite databases
MAX_LOG_LINES=500

# ---------------------------------------------------------------------------
ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $*" | tee -a "$LOG"; }

# Rotate log
if [ -f "$LOG" ] && [ "$(wc -l < "$LOG")" -gt "$MAX_LOG_LINES" ]; then
    tail -n 200 "$LOG" > "${LOG}.tmp" && mv "${LOG}.tmp" "$LOG"
fi

# ---------------------------------------------------------------------------
# 1. DISK CHECK
# ---------------------------------------------------------------------------
DISK_PCT=$(df / --output=pcent | tail -1 | tr -d ' %')
log "INFO: disk=${DISK_PCT}%"

if [ "$DISK_PCT" -ge "$DISK_WARN" ]; then
    log "WARN: disk ${DISK_PCT}% >= ${DISK_WARN}% — cleaning up"
    rm -f /tmp/*.py /tmp/*.html /tmp/*.sh /tmp/*.json 2>/dev/null || true
    PRUNED=$(sudo docker image prune -af 2>&1 | grep "Total reclaimed" || echo "0B")
    log "INFO: docker prune: $PRUNED"
    DISK_PCT=$(df / --output=pcent | tail -1 | tr -d ' %')
    log "INFO: disk after cleanup=${DISK_PCT}%"
fi

if [ "$DISK_PCT" -ge "$DISK_CRITICAL" ]; then
    log "ERROR: disk ${DISK_PCT}% still critical — manual intervention needed"
fi

# ---------------------------------------------------------------------------
# 2. CONTAINER HEALTH CHECK
# ---------------------------------------------------------------------------
CONTAINER_STATUS=$(sudo docker inspect --format='{{.State.Status}}' "$CONTAINER" 2>/dev/null)

if [ -z "$CONTAINER_STATUS" ]; then
    log "ERROR: container '$CONTAINER' not found — attempting cold start from $IMAGE"
    if ! sudo test -s "$ENV_FILE"; then
        log "ERROR: $ENV_FILE missing or empty — refusing cold start (app requires its secrets)"
        exit 1
    fi
    sudo docker run -d --name "$CONTAINER" --restart unless-stopped \
        -p 5003:5001 \
        -v /opt/anatomy-app-data:/data \
        --memory 419430400 --memory-swap 629145600 \
        --env-file "$ENV_FILE" \
        "$IMAGE" 2>&1 | tail -1
    sleep 15
    HTTP_CODE=$(curl -fsSo /dev/null -w "%{http_code}" --max-time 10 "$APP_URL" 2>/dev/null || echo "000")
    log "INFO: cold-start healthz=$HTTP_CODE"
    exit 0
fi

if [ "$CONTAINER_STATUS" = "running" ]; then
    HTTP_CODE=$(curl -fsSo /dev/null -w "%{http_code}" --max-time 10 "$APP_URL" 2>/dev/null || echo "000")
    if [ "$HTTP_CODE" = "200" ]; then
        log "OK: running, healthz=200"
    else
        log "WARN: running but healthz=$HTTP_CODE — restarting"
        sudo docker restart "$CONTAINER" 2>&1 | tail -1
        sleep 15
        HTTP_CODE=$(curl -fsSo /dev/null -w "%{http_code}" --max-time 10 "$APP_URL" 2>/dev/null || echo "000")
        log "INFO: post-restart healthz=$HTTP_CODE"
    fi

elif [ "$CONTAINER_STATUS" = "restarting" ]; then
    log "WARN: crash-looping — stop/start"
    sudo docker stop "$CONTAINER" 2>&1 | tail -1
    sleep 5
    sudo docker start "$CONTAINER" 2>&1 | tail -1
    sleep 15
    HTTP_CODE=$(curl -fsSo /dev/null -w "%{http_code}" --max-time 10 "$APP_URL" 2>/dev/null || echo "000")
    log "INFO: post-stop/start healthz=$HTTP_CODE"

elif [ "$CONTAINER_STATUS" = "exited" ] || [ "$CONTAINER_STATUS" = "dead" ]; then
    log "WARN: container $CONTAINER_STATUS — starting"
    sudo docker start "$CONTAINER" 2>&1 | tail -1
    sleep 15
    HTTP_CODE=$(curl -fsSo /dev/null -w "%{http_code}" --max-time 10 "$APP_URL" 2>/dev/null || echo "000")
    log "INFO: post-start healthz=$HTTP_CODE"

else
    log "INFO: status=$CONTAINER_STATUS"
fi
