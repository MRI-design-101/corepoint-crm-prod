#!/usr/bin/env bash
set -euo pipefail

LOG_FILE="/var/log/iu-fw-lockdown.log"
STAMP_FILE="/var/lib/iu-os/fw_lockdown.state"
LOCK_FILE="/var/lock/iu-fw-lockdown.lock"

log() {
    mkdir -p "$(dirname "$LOG_FILE")" "$(dirname "$STAMP_FILE")" 2>/dev/null || true
    printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG_FILE" 2>/dev/null || true
}

[ "$(id -u)" -eq 0 ] || exit 0

mkdir -p "$(dirname "$LOCK_FILE")" 2>/dev/null || true
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    exit 0
fi

GHOST_IP="$(ip -4 -o addr show dev ghosted0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1 || true)"
TS_IP="$(ip -4 -o addr show dev tailscale0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1 || true)"
HAS_GHOST=0
HAS_TS=0
[[ "$GHOST_IP" =~ ^10\.66\.66\. ]] && HAS_GHOST=1
[[ "$TS_IP" =~ ^100\. ]] && HAS_TS=1

# Preserve ghosted0 inbound allow rule whenever Ghosted is configured, even during restarts
if [ -f /etc/iu-ghosted-ref ] || [ -f /etc/wireguard/ghosted0.conf ]; then
    HAS_GHOST=1
fi

if [ "$HAS_GHOST" -eq 0 ] && [ "$HAS_TS" -eq 0 ]; then
    log "SKIP: neither ghosted0 nor tailscale0 active/configured"
    exit 0
fi

if ! command -v ufw >/dev/null 2>&1; then
    log "INSTALL: ufw missing; installing via apt-get"
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq && apt-get install -y -qq ufw >/dev/null
fi

CURRENT_STATUS="$(ufw status verbose 2>/dev/null || true)"
COMPLIANT=1
grep -q "^Status: active" <<< "$CURRENT_STATUS" || COMPLIANT=0
grep -q "Default: deny (incoming), allow (outgoing)" <<< "$CURRENT_STATUS" || COMPLIANT=0
if [ "$HAS_GHOST" -eq 1 ] && ! grep -qE "on ghosted0[[:space:]]+ALLOW IN" <<< "$CURRENT_STATUS"; then
    COMPLIANT=0
fi
if [ "$HAS_TS" -eq 1 ] && ! grep -qE "on tailscale0[[:space:]]+ALLOW IN" <<< "$CURRENT_STATUS"; then
    COMPLIANT=0
fi
# Strip LAN inbound exposure while leaving explicit 10.66.66.x mesh references untouched
if sed 's/10\.66\.66\.[0-9\/]*/MESH_IP/g' <<< "$CURRENT_STATUS" | grep -qE "192\.168\.|10\.[0-9]+\.|172\.(1[6-9]|2[0-9]|3[01])\."; then
    COMPLIANT=0
fi

if [ "$COMPLIANT" -eq 1 ]; then
    printf 'active|ghosted=%s|ts=%s|%s\n' "${GHOST_IP:-none}" "${TS_IP:-none}" "$(date -Iseconds)" > "$STAMP_FILE" 2>/dev/null || true
    exit 0
fi

log "APPLY: enforcing mesh-only inbound policy (ghosted=${GHOST_IP:-none} ts=${TS_IP:-none})"
ufw --force reset >/dev/null
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
[ "$HAS_GHOST" -eq 1 ] && ufw allow in on ghosted0 >/dev/null
[ "$HAS_TS" -eq 1 ] && ufw allow in on tailscale0 >/dev/null
systemctl enable ufw >/dev/null 2>&1 || true
ufw --force enable >/dev/null

printf 'active|ghosted=%s|ts=%s|%s\n' "${GHOST_IP:-none}" "${TS_IP:-none}" "$(date -Iseconds)" > "$STAMP_FILE" 2>/dev/null || true
log "OK: ufw locked to mesh interfaces (ghosted_allow=$HAS_GHOST ts_allow=$HAS_TS)"
