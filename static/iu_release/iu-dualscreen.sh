#!/usr/bin/env bash
set -u
export DISPLAY=:0
LOG="/tmp/iu-dualscreen.log"

XAUTH=$(ps -ef | awk '/Xorg/ && /-auth/ {for (i=1;i<=NF;i++) if ($i=="-auth") {print $(i+1); exit}}')
[ -n "${XAUTH:-}" ] && [ -r "$XAUTH" ] || XAUTH=$(ls -t /tmp/serverauth.* /home/iu_seat/.Xauthority 2>/dev/null | head -n1)
[ -r "${XAUTH:-}" ] || exit 0
export XAUTHORITY="$XAUTH"

ORDER=""
PRIMARY_OUT=""
CONF="/etc/iu-os/monitor_layout.conf"
[ -r "$CONF" ] && . "$CONF"

XR_OUT=$(xrandr --query 2>/dev/null) || exit 0
mapfile -t CONNECTED < <(echo "$XR_OUT" | awk '/ connected/{print $1}')
[ "${#CONNECTED[@]}" -gt 0 ] || exit 0

mode_available() {
  local out="$1" want="$2"
  echo "$XR_OUT" | awk -v o="$out" -v m="$want" '
    $1==o && $2=="connected" {f=1; next}
    /^[A-Za-z0-9-]+ (connected|disconnected)/ {f=0}
    f && $1==m {found=1; exit}
    END {exit (found ? 0 : 1)}
  '
}

ADDED_MODES=0
for OUT in "${CONNECTED[@]}"; do
  VAR="MODELINE_$(echo "$OUT" | tr 'a-z-' 'A-Z_')"
  ML_VAL="${!VAR:-}"
  if [ -n "$ML_VAL" ]; then
    read -r -a ML_ARGS <<< "$ML_VAL"
    ML_NAME="${ML_ARGS[0]//\"/}"
    ML_ARGS[0]="$ML_NAME"
    if ! mode_available "$OUT" "$ML_NAME"; then
      xrandr --newmode "${ML_ARGS[@]}" >>"$LOG" 2>&1 || true
      xrandr --addmode "$OUT" "$ML_NAME" >>"$LOG" 2>&1 || true
      ADDED_MODES=1
    fi
  fi
done
[ "$ADDED_MODES" -eq 1 ] && XR_OUT=$(xrandr --query 2>/dev/null) || true

PRIMARY=""
if [ -n "$PRIMARY_OUT" ] && echo "$XR_OUT" | awk -v o="$PRIMARY_OUT" '$1==o && $2=="connected"{found=1; exit} END{exit (found?0:1)}'; then
  PRIMARY="$PRIMARY_OUT"
fi
[ -n "$PRIMARY" ] || PRIMARY=$(echo "$XR_OUT" | awk '/^(eDP|LVDS)[0-9A-Za-z-]* connected/{print $1; exit}')
[ -n "$PRIMARY" ] || PRIMARY=$(echo "$XR_OUT" | awk '/ connected primary/{print $1; exit}')
[ -n "$PRIMARY" ] || PRIMARY="${CONNECTED[0]}"

declare -A IS_CONN=()
for o in "${CONNECTED[@]}"; do IS_CONN["$o"]=1; done

declare -A SEEN=()
ORDERED=()
if [ -n "$ORDER" ]; then
  for o in $ORDER; do
    if [ -n "${IS_CONN[$o]:-}" ] && [ -z "${SEEN[$o]:-}" ]; then
      ORDERED+=("$o"); SEEN["$o"]=1
    fi
  done
fi
if [ -z "${SEEN[$PRIMARY]:-}" ]; then
  ORDERED=("$PRIMARY" "${ORDERED[@]}"); SEEN["$PRIMARY"]=1
fi
for o in "${CONNECTED[@]}"; do
  if [ -z "${SEEN[$o]:-}" ]; then
    ORDERED+=("$o"); SEEN["$o"]=1
  fi
done

NEEDS_APPLY=0
REASON=""
PREV_X=-1
for OUT in "${ORDERED[@]}"; do
  GEOM=$(echo "$XR_OUT" | awk -v o="$OUT" '$1==o && $2=="connected" {for(i=3;i<=NF;i++) if ($i ~ /^[0-9]+x[0-9]+\+[0-9]+\+[0-9]+$/) {print $i; exit}}')
  if [ -z "$GEOM" ]; then
    NEEDS_APPLY=1; REASON="inactive:$OUT"; break
  fi
  CUR_MODE="${GEOM%%+*}"
  REST="${GEOM#*+}"
  CUR_X="${REST%%+*}"
  if [ "$CUR_X" -le "$PREV_X" ] && [ -n "$ORDER" ]; then
    NEEDS_APPLY=1; REASON="order:$OUT(x=$CUR_X<=$PREV_X)"; break
  fi
  PREV_X="$CUR_X"

  VAR="MODE_$(echo "$OUT" | tr 'a-z-' 'A-Z_')"
  WANT_MODE="${!VAR:-}"
  WANT_RES="${WANT_MODE%%_*}"
  if [ -n "$WANT_MODE" ] && mode_available "$OUT" "$WANT_MODE" && [ "$CUR_MODE" != "$WANT_RES" ]; then
    NEEDS_APPLY=1; REASON="mode:$OUT($CUR_MODE!=$WANT_RES)"; break
  fi
done

if [ "$NEEDS_APPLY" -eq 0 ]; then
  CUR_PRIMARY=$(echo "$XR_OUT" | awk '/ connected primary/{print $1; exit}')
  if [ "$CUR_PRIMARY" != "$PRIMARY" ]; then
    NEEDS_APPLY=1; REASON="primary:${CUR_PRIMARY:-none}!=$PRIMARY"
  fi
fi

if [ "$NEEDS_APPLY" -eq 0 ]; then
  if echo "$XR_OUT" | awk '$2=="disconnected" {for(i=3;i<=NF;i++) if ($i ~ /^[0-9]+x[0-9]+\+[0-9]+\+[0-9]+$/) exit 0} END{exit 1}'; then
    NEEDS_APPLY=1; REASON="disconnected_active"
  fi
fi

[ "$NEEDS_APPLY" -eq 0 ] && exit 0

CMD=(xrandr)
PREV=""
for OUT in "${ORDERED[@]}"; do
  VAR="MODE_$(echo "$OUT" | tr 'a-z-' 'A-Z_')"
  MODE_VAL="${!VAR:-}"
  CMD+=(--output "$OUT")
  [ "$OUT" = "$PRIMARY" ] && CMD+=(--primary)
  if [ -n "$MODE_VAL" ] && mode_available "$OUT" "$MODE_VAL"; then
    CMD+=(--mode "$MODE_VAL")
  else
    CMD+=(--auto)
  fi
  if [ -z "$PREV" ]; then
    CMD+=(--pos 0x0)
  else
    CMD+=(--right-of "$PREV")
  fi
  PREV="$OUT"
done

while IFS= read -r OFF_OUT; do
  [ -z "$OFF_OUT" ] && continue
  CMD+=(--output "$OFF_OUT" --off)
done < <(echo "$XR_OUT" | awk '/ disconnected/{print $1}')

echo "$(date '+%F %T') APPLY ($REASON): ${CMD[*]}" >>"$LOG"
if ! "${CMD[@]}" >>"$LOG" 2>&1; then
  echo "$(date '+%F %T') FAILED exit=$?" >>"$LOG"
elif pgrep -x tint2 >/dev/null 2>&1; then
  pkill -x tint2 2>/dev/null || true
  sleep 0.4
  if [ "$(id -u)" -eq 0 ]; then
    su -s /bin/bash iu_seat -c "DISPLAY=:0 XAUTHORITY='${XAUTH}' nohup tint2 -c /etc/xdg/tint2/tint2rc >/tmp/tint2.log 2>&1 &" || true
  else
    DISPLAY=:0 XAUTHORITY="${XAUTH}" nohup tint2 -c /etc/xdg/tint2/tint2rc >/tmp/tint2.log 2>&1 &
  fi
fi
