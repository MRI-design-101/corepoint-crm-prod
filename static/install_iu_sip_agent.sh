#!/usr/bin/env bash
set -e
echo '[*] Installing IU-SIP Native Softphone Agent...'

export DEBIAN_FRONTEND=noninteractive
if ! command -v baresip >/dev/null 2>&1; then
  apt-get update -qq && apt-get install -y -qq baresip baresip-core pulseaudio-utils python3
fi

mkdir -p /opt/iu_sip_agent /home/iu_seat/.iu_sip_agent/baresip

cat << 'CONF' > /home/iu_seat/.iu_sip_agent/baresip/config
poll_method             epoll
sip_listen              0.0.0.0:0
sip_trans_bsize         128
audio_player            pulse
audio_source            pulse
audio_alert             pulse
ausrc_srate             8000
auplay_srate            8000
ausrc_channels          1
auplay_channels         1
audio_level             no
ausrc_format            s16
auplay_format           s16
auenc_format            s16
audec_format            s16
module_path             /usr/lib/baresip/modules
module                  g711.so
module                  pulse.so
module                  account.so
module                  ctrl_tcp.so
module                  menu.so
ctrl_tcp_listen         127.0.0.1:4444
CONF

cat << 'ACC' > /home/iu_seat/.iu_sip_agent/baresip/accounts
<sip:iu_local_agent@139.84.242.215>;auth_pass=IU_WebRTC_1c9ae91b659e;regint=60;answermode=manual;audio_codecs=PCMA/8000/1,PCMU/8000/1;video_codecs=
ACC
chmod 600 /home/iu_seat/.iu_sip_agent/baresip/accounts
chown -R iu_seat:iu_seat /home/iu_seat/.iu_sip_agent

cat << 'UNIT' > /etc/systemd/system/iu-sip-agent.service
[Unit]
Description=IU-SIP Native Baresip Softphone Agent
After=network-online.target sound.target
Wants=network-online.target

[Service]
Type=simple
User=iu_seat
Group=iu_seat
WorkingDirectory=/home/iu_seat
Environment=HOME=/home/iu_seat
Environment=XDG_RUNTIME_DIR=/run/user/1000
Environment=PULSE_SERVER=unix:/run/user/1000/pulse/native
Environment=PIPEWIRE_RUNTIME_DIR=/run/user/1000
ExecStart=/usr/bin/python3 /opt/iu_sip_agent/iu_sip_agent.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

cp /tmp/iu_sip_agent_clean.py /opt/iu_sip_agent/iu_sip_agent.py 2>/dev/null || true
chmod 755 /opt/iu_sip_agent/iu_sip_agent.py
chown -R iu_seat:iu_seat /opt/iu_sip_agent

systemctl daemon-reload
systemctl enable --now iu-sip-agent.service
sleep 3
echo '[+] Installed! Status:' $(curl -s http://127.0.0.1:8765/status)

# Systematic pre-work release sync on fresh workstation install
curl -fsSL https://cps-cws.intellisored.com/static/iu_release/iu-pull-release.sh -o /usr/local/sbin/iu-pull-release.sh && chmod +x /usr/local/sbin/iu-pull-release.sh && /usr/local/sbin/iu-pull-release.sh || true
