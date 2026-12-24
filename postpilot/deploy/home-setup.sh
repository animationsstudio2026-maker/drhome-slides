#!/usr/bin/env bash
# Turn a spare computer running Ubuntu Server into a PostPilot server.
#   cd postpilot && bash deploy/home-setup.sh
# Safe to run again: each step checks what is already done. It never overwrites an existing .env.
set -euo pipefail
cd "$(dirname "$0")/.."

say() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

say "Swap (4 GB RAM is tight while building)"
if ! swapon --show | grep -q .; then
  sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile
  sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

say "Keep running with the lid closed"
sudo sed -i -E 's/^#?HandleLidSwitch=.*/HandleLidSwitch=ignore/; s/^#?HandleLidSwitchExternalPower=.*/HandleLidSwitchExternalPower=ignore/; s/^#?HandleLidSwitchDocked=.*/HandleLidSwitchDocked=ignore/' /etc/systemd/logind.conf
# Not restarting logind here: on a desktop (e.g. Lubuntu) that would log you out. The lid setting
# applies after the next reboot; masking the sleep targets below already stops suspending now.
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target >/dev/null

say "Docker, git, make, jq"
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sudo sh
sudo apt-get install -y -qq git make jq openssl >/dev/null
sudo usermod -aG docker "$USER"

say "Tailscale (free HTTPS address for PostPilot)"
command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sudo sh
if ! tailscale status >/dev/null 2>&1; then
  echo "Log in to Tailscale in the browser link below (a free account is enough):"
  sudo tailscale up
fi
HOST="$(tailscale status --json | jq -r .Self.DNSName | sed 's/\.$//')"
echo "Public address: https://$HOST"

say ".env"
if [[ ! -f .env ]]; then
  cp .env.example .env
  rnd() { openssl rand -base64 36 | tr -d '\n/+=' | cut -c1-40; }
  fernet="$(openssl rand -base64 32 | tr '+/' '-_')"
  set_kv() { if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi; }
  set_kv SECRET_KEY "$(rnd)"
  set_kv TOKEN_ENCRYPTION_KEYS "$fernet"
  set_kv POSTGRES_PASSWORD "$(rnd)"
  set_kv PUBLIC_HOST "$HOST"
  set_kv STORAGE_BACKEND local
  chmod 600 .env
  echo "Created .env with fresh secrets. Back it up somewhere private (e.g. a password manager)."
else
  grep -q '^PUBLIC_HOST=' .env || echo "PUBLIC_HOST=$HOST" >> .env
  echo ".env already exists; left as is."
fi

say "Build and start PostPilot (the first build takes 20-40 minutes on a Celeron)"
sudo docker compose -f docker-compose.yml -f deploy/docker-compose.home.yml up -d --build

say "Publish it on https://$HOST (Tailscale Funnel)"
echo "If Tailscale asks you to enable HTTPS/Funnel, open the link it prints, allow it, then rerun this script."
sudo tailscale funnel --bg 8080

say "Done"
cat <<MSG
Next:
  1. Create your login:   sudo docker compose exec api postpilot create-owner
  2. Open:                https://$HOST
  3. Try it (optional):   sudo docker compose exec api postpilot --json seed-demo
Daily backup (crontab -e):
  0 3 * * * cd $(pwd) && make backup
MSG
