#!/bin/bash
# =============================================================================
# Anatomy & Physiology App — Watchdog
# Invoked every 5 minutes by the anatomy-watchdog.timer systemd unit (as root).
# Checks that the anatomy-app container is running and that /healthz returns 200.
# Recreates the container from the known-good image if it is missing.
# Disk cleanup is intentionally left to docker-safe-prune.sh (called from the
# host disk watchdogs), so this script never deletes images.
# Logs go to stdout (captured by journald: journalctl -u anatomy-watchdog).
# =============================================================================

CONTAINER="anatomy-app"
IMAGE="anatomy-app:env-20261128"          # keep in sync with the live container's image
ENV_FILE="/opt/anatomy-runtime/.env"      # root-only (600); required by the app
APP_URL="http://127.0.0.1:5003/healthz"

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $*"; }

healthz() {
    curl -fsSo /dev/null -w "%{http_code}" --max-time 10 "$APP_URL" 2>/dev/null || echo "000"
}

CONTAINER_STATUS=$(docker inspect --format='{{.State.Status}}' "$CONTAINER" 2>/dev/null || true)

if [ -z "$CONTAINER_STATUS" ]; then
    log "ERROR: container '$CONTAINER' not found — attempting cold start from $IMAGE"
    if [ ! -s "$ENV_FILE" ]; then
        log "ERROR: $ENV_FILE missing or empty — refusing cold start (app requires its secrets)"
        exit 1
    fi
    docker run -d --name "$CONTAINER" --restart unless-stopped \
        -p 5003:5001 \
        -v /opt/anatomy-app-data:/data \
        --memory 419430400 --memory-swap 629145600 \
        --env-file "$ENV_FILE" \
        "$IMAGE" 2>&1 | tail -1
    sleep 15
    HTTP_CODE=$(healthz)
    log "INFO: cold-start healthz=$HTTP_CODE"
    [ "$HTTP_CODE" = "200" ] && exit 0 || exit 1
fi

if [ "$CONTAINER_STATUS" = "running" ]; then
    HTTP_CODE=$(healthz)
    if [ "$HTTP_CODE" = "200" ]; then
        log "OK: running, healthz=200"
    else
        log "WARN: running but healthz=$HTTP_CODE — restarting"
        docker restart "$CONTAINER" 2>&1 | tail -1
        sleep 15
        HTTP_CODE=$(healthz)
        log "INFO: post-restart healthz=$HTTP_CODE"
        [ "$HTTP_CODE" = "200" ] && exit 0 || exit 1
    fi

elif [ "$CONTAINER_STATUS" = "restarting" ]; then
    log "WARN: crash-looping — stop/start"
    docker stop "$CONTAINER" 2>&1 | tail -1
    sleep 5
    docker start "$CONTAINER" 2>&1 | tail -1
    sleep 15
    HTTP_CODE=$(healthz)
    log "INFO: post-stop/start healthz=$HTTP_CODE"

elif [ "$CONTAINER_STATUS" = "exited" ] || [ "$CONTAINER_STATUS" = "dead" ]; then
    log "WARN: container $CONTAINER_STATUS — starting"
    docker start "$CONTAINER" 2>&1 | tail -1
    sleep 15
    HTTP_CODE=$(healthz)
    log "INFO: post-start healthz=$HTTP_CODE"

else
    log "INFO: status=$CONTAINER_STATUS"
fi
