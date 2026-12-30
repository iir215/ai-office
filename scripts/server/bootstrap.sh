#!/usr/bin/env bash
# One-time hardening + Docker setup for a fresh Ubuntu 24.04 VPS (after the old server was lost).
# Run as the sudo user that has your SSH key:   sudo bash bootstrap.sh
# Check that your key login works BEFORE running: password login over SSH is switched off here.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then echo "run with sudo"; exit 1; fi
APP_USER="${SUDO_USER:-ubuntu}"
if ! [ -s "/home/$APP_USER/.ssh/authorized_keys" ]; then
  echo "no SSH key in /home/$APP_USER/.ssh/authorized_keys - add it first, or you will be locked out"; exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get upgrade -y
apt-get install -y ca-certificates curl gnupg ufw fail2ban unattended-upgrades nginx certbot python3-certbot-nginx

# Security updates install themselves.
dpkg-reconfigure -f noninteractive unattended-upgrades

# SSH: keys only, no root login.
# sshd keeps the FIRST value it reads and reads sshd_config.d/ alphabetically, so our file must sort
# before cloud-init's 50-cloud-init.conf (which ships "PasswordAuthentication yes" on many VPS images).
rm -f /etc/ssh/sshd_config.d/90-hardening.conf
sed -i 's/^[[:space:]]*PasswordAuthentication[[:space:]]\+yes/PasswordAuthentication no/I' \
  /etc/ssh/sshd_config.d/*.conf /etc/ssh/sshd_config 2>/dev/null || true
cat > /etc/ssh/sshd_config.d/00-hardening.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
MaxAuthTries 3
EOF
sshd -t
systemctl reload ssh || systemctl reload sshd
sshd -T | grep -qi '^passwordauthentication no' || { echo "password login is still on"; exit 1; }

# Firewall: only SSH and web in. Docker publishes nothing outside 127.0.0.1 in our compose file.
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
# Mining pool used by the miner found on the old server (Oct 2026).
ufw deny out to 185.10.68.143
ufw --force enable

# fail2ban for sshd (bans an IP for 1 h after 5 failures).
cat > /etc/fail2ban/jail.d/sshd.local <<'EOF'
[sshd]
enabled = true
maxretry = 5
bantime = 1h
EOF
systemctl enable --now fail2ban
systemctl restart fail2ban

# Docker (official repo).
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -y
apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
usermod -aG docker "$APP_USER"

# Docker ignores ufw for published ports: make sure nothing is published on 0.0.0.0 by default.
mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<'EOF'
{ "ip": "127.0.0.1", "log-driver": "json-file", "log-opts": { "max-size": "20m", "max-file": "3" } }
EOF
systemctl restart docker

mkdir -p "/home/$APP_USER/ai-office" "/home/$APP_USER/backups"
chown -R "$APP_USER:$APP_USER" "/home/$APP_USER/ai-office" "/home/$APP_USER/backups"

echo "done. Log out and back in (docker group), then copy the project to ~/ai-office."
