#!/bin/bash
# Minimal XFCE + XRDP + Chromium + Playwright (1GB VPS için)
set -euo pipefail
LOG=/root/desktop-setup.log
exec > >(tee -a "$LOG") 2>&1
echo "=== DESKTOP SETUP $(date -u +%Y%m%d-%H%M%S) ==="

# 1GB swap
if [ ! -f /swapfile ]; then
  echo "[swap] creating 1G swapfile..."
  fallocate -l 1G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "[swap] OK"
else
  echo "[swap] already exists"
  swapon /swapfile 2>/dev/null || true
fi

export DEBIAN_FRONTEND=noninteractive
echo "[apt] update..."
apt-get update -qq
echo "[apt] upgrade..."
apt-get upgrade -y -qq

echo "[apt] minimal XFCE + XRDP (no xfce4-goodies)..."
apt-get install -y --no-install-recommends \
  xfce4 \
  xrdp \
  dbus-x11 \
  xorg \
  xorgxrdp \
  fonts-liberation \
  fontconfig \
  wget \
  ca-certificates

echo "[apt] Chromium..."
if apt-cache show chromium-browser >/dev/null 2>&1; then
  apt-get install -y --no-install-recommends chromium-browser || true
fi
if ! command -v chromium-browser >/dev/null 2>&1 && ! command -v chromium >/dev/null 2>&1; then
  apt-get install -y --no-install-recommends chromium 2>/dev/null || snap install chromium 2>/dev/null || true
fi

echo "[xrdp] xfce session..."
echo "xfce4-session" > /root/.xsession
chmod +x /root/.xsession
echo "xfce4-session" > /etc/skel/.xsession

if ! grep -q 'startxfce4' /etc/xrdp/startwm.sh; then
  sed -i '/^\. \/etc\/X11\/Xsession/i startxfce4' /etc/xrdp/startwm.sh 2>/dev/null || true
fi

systemctl enable xrdp
systemctl restart xrdp

echo "[firewall] ufw 3389..."
apt-get install -y ufw >/dev/null 2>&1 || true
ufw allow OpenSSH >/dev/null 2>&1 || ufw allow 22/tcp >/dev/null 2>&1 || true
ufw allow 3389/tcp >/dev/null 2>&1 || true
echo "y" | ufw enable >/dev/null 2>&1 || true

echo "[node] install..."
apt-get install -y nodejs npm

echo "[playwright] chromium..."
cd /root
npx --yes playwright@latest install chromium
npx --yes playwright install-deps chromium || apt-get install -y \
  libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
  libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 \
  libpango-1.0-0 libcairo2 libasound2t64 libatspi2.0-0

echo "[python playwright] host..."
apt-get install -y python3-pip python3-venv
python3 -m pip install --break-system-packages playwright 2>/dev/null || python3 -m pip install playwright
python3 -m playwright install chromium 2>/dev/null || true

echo "=== DONE ==="
free -h
systemctl is-active xrdp
ss -tlnp | grep 3389 || true
command -v chromium-browser || command -v chromium || echo "chromium: snap?"
node -v || true
npx playwright --version 2>/dev/null || true
docker ps --format '{{.Names}}' || true
