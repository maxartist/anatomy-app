#!/bin/bash
# =============================================================================
# Memory Watchdog — prevents single container from OOM-killing the server
# Invoked every 5 minutes by the memory-watchdog.timer systemd unit (as root).
# Log: /var/log/memory-watchdog.log and the systemd journal (journalctl -u memory-watchdog).
# =============================================================================

LOG="/var/log/memory-watchdog.log"
MAX_LOG_BYTES=204800   # ~200KB before rotation

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $*" | tee -a "$LOG"; }

# Rotate log if too large
if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt "$MAX_LOG_BYTES" ]; then
    tail -c 102400 "$LOG" > "${LOG}.tmp" && mv "${LOG}.tmp" "$LOG"
fi

# ---------------------------------------------------------------------------
# 1. SYSTEM MEMORY CHECK
# ---------------------------------------------------------------------------
AVAIL_MB=$(awk '/MemAvailable/ {printf "%d", $2/1024}' /proc/meminfo)
SWAP_USED_MB=$(awk '/SwapTotal/ {t=$2} /SwapFree/ {f=$2} END {printf "%d", (t-f)/1024}' /proc/meminfo)
LOAD1=$(awk '{print $1}' /proc/loadavg)

log "SYS: avail=${AVAIL_MB}MB swap_used=${SWAP_USED_MB}MB load1=${LOAD1}"

# ---------------------------------------------------------------------------
# 2. PER-CONTAINER MEMORY CHECK
# ---------------------------------------------------------------------------

# ynp-assistant — limit 1400MB, restart if > 1250MB (prevents churn)
YNP_MEM_BYTES=$(docker stats --no-stream --format '{{.MemUsage}}' ynp-assistant 2>/dev/null | grep -oP '^\S+' | awk '
    /GiB/ {printf "%d", $1*1024}
    /MiB/ {printf "%d", $1}
    /kB/  {printf "%d", $1/1024}
' 2>/dev/null || echo "0")

if [ -n "$YNP_MEM_BYTES" ] && [ "$YNP_MEM_BYTES" -gt "0" ] 2>/dev/null; then
    log "ynp-assistant: ${YNP_MEM_BYTES}MB"
    if [ "$YNP_MEM_BYTES" -gt "1250" ] 2>/dev/null; then
        log "WARN: ynp-assistant mem ${YNP_MEM_BYTES}MB > 1250MB threshold - restarting to reclaim memory"
        docker restart ynp-assistant 2>&1 | tail -1
        sleep 10
        YNP_MEM_AFTER=$(docker stats --no-stream --format '{{.MemUsage}}' ynp-assistant 2>/dev/null | grep -oP '^\S+')
        log "INFO: ynp-assistant mem after restart: ${YNP_MEM_AFTER}"
    fi
fi

# anatomy-app — limit 400MB, restart if > 350MB
ANAT_MEM_BYTES=$(docker stats --no-stream --format '{{.MemUsage}}' anatomy-app 2>/dev/null | grep -oP '^\S+' | awk '
    /GiB/ {printf "%d", $1*1024}
    /MiB/ {printf "%d", $1}
    /kB/  {printf "%d", $1/1024}
' 2>/dev/null || echo "0")

if [ -n "$ANAT_MEM_BYTES" ] && [ "$ANAT_MEM_BYTES" -gt "0" ] 2>/dev/null; then
    log "anatomy-app: ${ANAT_MEM_BYTES}MB"
    if [ "$ANAT_MEM_BYTES" -gt "350" ] 2>/dev/null; then
        log "WARN: anatomy-app mem ${ANAT_MEM_BYTES}MB > 350MB threshold — restarting"
        docker restart anatomy-app 2>&1 | tail -1
        log "INFO: anatomy-app restarted"
    fi
fi

# pcep-app — limit 300MB, restart if > 250MB
PCEP_MEM_BYTES=$(docker stats --no-stream --format '{{.MemUsage}}' pcep-app 2>/dev/null | grep -oP '^\S+' | awk '
    /GiB/ {printf "%d", $1*1024}
    /MiB/ {printf "%d", $1}
    /kB/  {printf "%d", $1/1024}
' 2>/dev/null || echo "0")

if [ -n "$PCEP_MEM_BYTES" ] && [ "$PCEP_MEM_BYTES" -gt "0" ] 2>/dev/null; then
    log "pcep-app: ${PCEP_MEM_BYTES}MB"
    if [ "$PCEP_MEM_BYTES" -gt "250" ] 2>/dev/null; then
        log "WARN: pcep-app mem ${PCEP_MEM_BYTES}MB > 250MB threshold — restarting"
        docker restart pcep-app 2>&1 | tail -1
        log "INFO: pcep-app restarted"
    fi
fi

# ---------------------------------------------------------------------------
# 3. SYSTEM OVERLOAD GUARD
# ---------------------------------------------------------------------------
# If load average > 10 AND available RAM < 300MB, restart ynp-assistant (largest)
LOAD_INT=$(echo "$LOAD1" | cut -d'.' -f1)
if [ "$LOAD_INT" -ge "10" ] && [ "$AVAIL_MB" -lt "300" ] 2>/dev/null; then
    log "CRITICAL: load=${LOAD1} avail=${AVAIL_MB}MB — force-restarting ynp-assistant"
    docker restart ynp-assistant 2>&1 | tail -1
    sleep 15
    AVAIL_AFTER=$(awk '/MemAvailable/ {printf "%d", $2/1024}' /proc/meminfo)
    log "INFO: avail after emergency restart: ${AVAIL_AFTER}MB"
fi
