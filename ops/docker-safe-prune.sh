#!/bin/bash
# =============================================================================
# docker-safe-prune.sh
# Remove unused Docker images, but never delete:
#   - any image referenced by a container (running or stopped)
#   - any image whose tag is listed in /etc/docker-image-keep.tags
#   - any image tagged *:rollback-* (rollback snapshots)
#
# Usage:
#   docker-safe-prune.sh [--dry-run] [--until DURATION]
#     --until   only consider images older than DURATION (same form as
#               docker prune's until filter, e.g. 168h)
# =============================================================================
set -euo pipefail

KEEP_FILE="${KEEP_FILE:-/etc/docker-image-keep.tags}"
DRY_RUN=0
UNTIL=""

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --until) UNTIL="${2:-}"; shift 2 ;;
        -h|--help) grep -E '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done

# IDs referenced by any container (running or stopped) are always kept.
mapfile -t USED_IDS < <(docker ps -aq | xargs -r docker inspect --format '{{.Image}}' | sort -u)

is_used() {
    local id="$1"
    local u
    for u in "${USED_IDS[@]+"${USED_IDS[@]}"}"; do
        [ "$id" = "$u" ] && return 0
        # match short or long form
        [ "${id#sha256:}" = "${u#sha256:}" ] && return 0
    done
    return 1
}

tag_is_kept() {
    local repo="$1" tag="$2"
    # Always keep rollback snapshots, even if not listed in the keep file.
    case "$tag" in
        rollback-*) return 0 ;;
    esac
    [ -f "$KEEP_FILE" ] || return 1
    # Exact repo:tag, or a repo:* wildcard, or a bare tag pattern.
    local line
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%%#*}"
        line="$(echo "$line" | tr -d ' \t\r')"
        [ -z "$line" ] && continue
        [ "$line" = "${repo}:${tag}" ] && return 0
        [ "$line" = "${repo}:*" ] && return 0
    done < "$KEEP_FILE"
    return 1
}

# Collect unique image IDs, then decide per ID (an ID may have several tags).
# Format: ID REPO TAG CREATED_EPOCH
mapfile -t ROWS < <(docker images --no-trunc --format '{{.ID}} {{.Repository}} {{.Tag}} {{.CreatedAt}}')

declare -A ID_KEEP ID_AGE_OK ID_TAGS
now_epoch=$(date +%s)
until_sec=0
if [ -n "$UNTIL" ]; then
    # Support Ns, Nm, Nh, Nd
    num="${UNTIL%%[smhd]*}"
    unit="${UNTIL##*[0-9]}"
    case "$unit" in
        s) until_sec=$num ;;
        m) until_sec=$((num * 60)) ;;
        h) until_sec=$((num * 3600)) ;;
        d) until_sec=$((num * 86400)) ;;
        *) echo "Bad --until value: $UNTIL" >&2; exit 2 ;;
    esac
fi

while IFS= read -r row; do
    [ -z "$row" ] && continue
    id="${row%% *}"
    rest="${row#* }"
    repo="${rest%% *}"
    rest2="${rest#* }"
    tag="${rest2%% *}"
    created="${rest2#* }"
    ID_TAGS["$id"]+="${repo}:${tag} "
    if is_used "$id" || tag_is_kept "$repo" "$tag"; then
        ID_KEEP["$id"]=1
    fi
    if [ -n "$UNTIL" ]; then
        # CreatedAt looks like "2026-11-28 23:34:23.585919362 -0500 EST"
        created_epoch=$(date -d "$(echo "$created" | awk '{print $1,$2,$3}')" +%s 2>/dev/null || echo 0)
        age=$((now_epoch - created_epoch))
        if [ "$created_epoch" -gt 0 ] && [ "$age" -ge "$until_sec" ]; then
            ID_AGE_OK["$id"]=1
        fi
    else
        ID_AGE_OK["$id"]=1
    fi
done <<EOR
$(printf '%s\n' "${ROWS[@]+"${ROWS[@]}"}")
EOR

deleted=0
reclaimed_hint=""
for id in $(printf '%s\n' "${!ID_TAGS[@]}" | sort); do
    [ -n "${ID_KEEP[$id]+x}" ] && continue
    [ -n "${ID_AGE_OK[$id]+x}" ] || continue
    tags="${ID_TAGS[$id]}"
    if [ "$DRY_RUN" = 1 ]; then
        echo "WOULD DELETE $id  $tags"
        deleted=$((deleted + 1))
    else
        echo "DELETE $id  $tags"
        docker rmi -- "$id" >/dev/null && deleted=$((deleted + 1)) || echo "WARN: failed to remove $id"
    fi
done

if [ "$DRY_RUN" = 1 ]; then
    echo "dry-run: $deleted unused image(s) would be removed"
else
    echo "removed $deleted unused image(s)"
fi
