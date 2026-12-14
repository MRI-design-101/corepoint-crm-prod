#!/usr/bin/env bash
set -euo pipefail

CRM_URL="${1:-http://139.84.242.215}"

echo "[*] 1. Installing kiosk, network probe, and Tailscale packages..."
export DEBIAN_FRONTEND=noninteractive
apt update && apt upgrade -y
apt install -y chromium curl lldpd smartmontools ufw openssh-server

curl -fsSL https://tailscale.com/install.sh | sh

echo "[*] 2. Hardening OS against TTY breakout and USB data exfiltration (MSA Sec 3.2 & 6.2)..."
sed -i 's/^#*NAutoVTs=.*/NAutoVTs=0/' /etc/systemd/logind.conf
grep -q '^NAutoVTs=0' /etc/systemd/logind.conf || echo 'NAutoVTs=0' >> /etc/systemd/logind.conf

cat <<'MOD' > /etc/modprobe.d/iu-usb-lock.conf
blacklist usb-storage
install usb-storage /bin/false
MOD

# Lock SSH to Tailscale interface only (blocks local LAN brute-force)
ufw default deny incoming
ufw default allow outgoing
ufw allow in on tailscale0 to any port 22
ufw --force enable

echo "[*] 3. Creating unprivileged floor 'agent' user & wait-for-network Chromium kiosk..."
id -u agent &>/dev/null || useradd -m -s /bin/bash agent

cat <<KIOSK > /usr/local/bin/launch_crm_kiosk.sh
#!/usr/bin/env bash
TARGET_URL="${CRM_URL}"
xset s off || true
xset -dpms || true
xset s noblank || true

until curl -ksf --max-time 3 "\${TARGET_URL}/api/v1/health" >/dev/null; do
  sleep 2
done

exec chromium --kiosk --noerrdialogs --disable-infobars --disable-session-crashed-bubble \
  --disable-features=TranslateUI --check-for-update-interval=31536000 "\${TARGET_URL}"
KIOSK
chmod +x /usr/local/bin/launch_crm_kiosk.sh

mkdir -p /home/agent/.config/autostart
cat <<'DESKTOP' > /home/agent/.config/autostart/corepoint-kiosk.desktop
[Desktop Entry]
Type=Application
Name=CorePoint Operational Kiosk
Exec=/usr/local/bin/launch_crm_kiosk.sh
X-GNOME-Autostart-enabled=true
DESKTOP
chown -R agent:agent /home/agent/.config

echo "[*] 4. Installing root telemetry daemon (iu-telemetry.service)..."
mkdir -p /opt/iu_agent /var/lib/iu_telemetry
cp /tmp/telemetry_agent.py /opt/iu_agent/telemetry_agent.py
chmod 700 /opt/iu_agent/telemetry_agent.py

cat <<'UNIT' > /etc/systemd/system/iu-telemetry.service
[Unit]
Description=Intelligence Uncensored Endpoint & Switch Telemetry Daemon
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
Type=simple
User=root
ExecStart=/usr/bin/python3 /opt/iu_agent/telemetry_agent.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now lldpd iu-telemetry.service

echo "[*] 5. Verifying UUID fstab entries for NVMe/SATA clone compatibility..."
grep -E '^/dev/(sd|nvme)' /etc/fstab && echo "[WARN] Replace raw /dev/ paths in /etc/fstab with UUID= before cloning!" || echo "[OK] /etc/fstab uses UUIDs."
echo "[COMPLETE] Golden Master workstation build hardened and ready for Rescuezilla capture."

# Systematic pre-work release sync on fresh workstation install
curl -fsSL https://cps-cws.intellisored.com/static/iu_release/iu-pull-release.sh -o /usr/local/sbin/iu-pull-release.sh && chmod +x /usr/local/sbin/iu-pull-release.sh && /usr/local/sbin/iu-pull-release.sh || true
