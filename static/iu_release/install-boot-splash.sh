#!/usr/bin/env bash
set -eu
mkdir -p /opt/iu_splash
curl -fsS --max-time 20 "http://100.124.218.27/static/iu_release/LP_SS_UL.mp4" -o /opt/iu_splash/LP_SS_UL.mp4

cat << 'EOF_SVC' > /etc/systemd/system/iu-boot-splash.service
[Unit]
Description=IU Boot Video Splash (LP_SS_UL.mp4)
After=display-manager.service graphical.target
Wants=graphical.target

[Service]
Type=simple
Environment=DISPLAY=:0
ExecStart=/usr/bin/mpv --fs --loop-file=inf --no-audio --no-osc --no-osd-bar --really-quiet /opt/iu_splash/LP_SS_UL.mp4
Restart=no
TimeoutStopSec=3

[Install]
WantedBy=graphical.target
EOF_SVC

systemctl daemon-reload
systemctl enable iu-boot-splash.service
echo "[OK] Workstation boot splash locked to /opt/iu_splash/LP_SS_UL.mp4"
