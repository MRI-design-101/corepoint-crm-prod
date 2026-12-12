#!/usr/bin/env bash
LAPTOPS=("100.102.102.121" "100.119.225.10" "100.87.226.101" "100.114.46.18" "100.113.144.90" "100.95.50.62" "100.127.174.45")

B64_PATCH="CmltcG9ydCBzeXMKcCA9ICIvdXNyL2xvY2FsL3NiaW4vaXUtc2VsZmhlYWwuc2giCndpdGggb3BlbihwLCAiciIpIGFzIGY6CiAgICBsaW5lcyA9IGYucmVhZGxpbmVzKCkKbmV3X2xpbmVzID0gW10KbW9kaWZpZWQgPSBGYWxzZQpmb3IgbGluZSBpbiBsaW5lczoKICAgIGlmICJIMzYwMVBfMTA1QiIgaW4gbGluZSBhbmQgIkFDVElWRV9TU0lEIiBpbiBsaW5lOgogICAgICAgIG5ld19saW5lcy5hcHBlbmQoJ2lmIFsgLW4gIiRBQ1RJVkVfU1NJRCIgXSAmJiAhIGVjaG8gIiRBQ1RJVkVfU1NJRCIgfCBncmVwIC1FcSAiXihDUFMuKnxIMzYwMVBfLiopJCI7IHRoZW5cbicpCiAgICAgICAgbW9kaWZpZWQgPSBUcnVlCiAgICBlbHNlOgogICAgICAgIG5ld19saW5lcy5hcHBlbmQobGluZSkKaWYgbW9kaWZpZWQ6CiAgICB3aXRoIG9wZW4ocCwgInciKSBhcyBmOgogICAgICAgIGYud3JpdGVsaW5lcyhuZXdfbGluZXMpCiAgICBwcmludCgiU1VDQ0VTU19QQVRDSEVEIikKZWxzZToKICAgIHByaW50KCJOT19DSEFOR0VfTkVFREVEIikK"

while true; do
  for ip in "${LAPTOPS[@]}"; do
    if ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=2 root@"$ip" "test -f /usr/local/sbin/iu-selfheal.sh" 2>/dev/null; then
      CHECK=$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no root@"$ip" "grep -c CPS.* /usr/local/sbin/iu-selfheal.sh 2>/dev/null" 2>/dev/null | tail -n1 | tr -dc "0-9")
      LOCK=$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no root@"$ip" "test -f /var/lib/iu-os/HARD_LOCK && echo 1 || echo 0" 2>/dev/null | tail -n1 | tr -dc "0-9")
      if [ "${CHECK:-0}" -eq 0 ] || [ "${LOCK:-0}" -eq 1 ]; then
        echo "[$(date -Is)] Patching and unlocking node $ip..."
        ssh -o BatchMode=yes -o StrictHostKeyChecking=no root@"$ip" "
          echo  | base64 -d | python3
          rm -f /var/lib/iu-os/HARD_LOCK /var/lib/iu-os/SCORCHED
          echo 0 > /var/lib/iu-os/strikes
          systemctl restart iu-selfheal.service 2>/dev/null || true
        "
      fi
    fi
  done
  sleep 15
done
