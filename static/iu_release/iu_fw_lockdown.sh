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

# Prevent concurrent ufw --force reset runs from colliding on YYYYMMDD_HHMMSS backup filenames
mkdir -p "$(dirname "$LOCK_FILE")" 2>/dev/null || true
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    exit 0
fi

if ! ip link show tailscale0 >/dev/null 2>&1; then
    log "SKIP: tailscale0 interface not present yet"
    exit 0
fi

TS_IP="$(ip -4 -o addr show dev tailscale0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n1)"
if [[ ! "$TS_IP" =~ ^100\. ]]; then
    log "SKIP: tailscale0 has no 100.x.y.z IPv4 address yet"
    exit 0
fi

if ! command -v ufw >/dev/null 2>&1; then
    log "INSTALL: ufw missing; installing via apt-get"
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq && apt-get install -y -qq ufw >/dev/null
fi

CURRENT_STATUS="$(ufw status verbose 2>/dev/null || true)"
if grep -q "^Status: active" <<< "$CURRENT_STATUS" \
   && grep -q "Default: deny (incoming), allow (outgoing)" <<< "$CURRENT_STATUS" \
   && grep -qE "on tailscale0[[:space:]]+ALLOW IN" <<< "$CURRENT_STATUS" \
   && ! grep -qE "192\.168\.|10\.[0-9]+\.|172\.(1[6-9]|2[0-9]|3[01])\." <<< "$CURRENT_STATUS"; then
    printf 'active|%s|%s\n' "$TS_IP" "$(date -Iseconds)" > "$STAMP_FILE" 2>/dev/null || true
    exit 0
fi

log "APPLY: enforcing strict tailscale0-only inbound policy & stripping LAN rules (ts_ip=$TS_IP)"
ufw --force reset >/dev/null
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow in on tailscale0 >/dev/null
systemctl enable ufw >/dev/null 2>&1 || true
ufw --force enable >/dev/null

printf 'active|%s|%s\n' "$TS_IP" "$(date -Iseconds)" > "$STAMP_FILE" 2>/dev/null || true
log "OK: ufw locked strictly to tailscale0 ($TS_IP); all 192.168.10.0/24 inbound rules removed"
