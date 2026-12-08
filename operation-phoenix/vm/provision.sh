#!/usr/bin/env bash
# Operation Phoenix - provision the guest (run INSIDE the Ubuntu VM with sudo).
#   sudo ./vm/provision.sh            Docker + Compose + firewall
#   sudo WITH_K3S=1 ./vm/provision.sh also install k3s (single-node Kubernetes)
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }
OPERATOR=${SUDO_USER:-phoenix}

echo ">> Base packages and updates"
apt-get update -y
apt-get install -y ca-certificates curl gnupg ufw jq unattended-upgrades
dpkg-reconfigure -f noninteractive unattended-upgrades       # automatic security patches

echo ">> Docker Engine + Compose plugin (official repository)"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
# shellcheck source=/dev/null
. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -y
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
usermod -aG docker "$OPERATOR"

echo ">> Docker daemon hardening"
cat > /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" },
  "live-restore": true,
  "no-new-privileges": true,
  "userland-proxy": false
}
EOF
systemctl enable --now docker
systemctl restart docker

echo ">> Firewall (default deny inbound)"
# NOTE: Docker writes its own iptables rules ahead of ufw, so ports PUBLISHED by
# docker compose are reachable even without a ufw rule. To keep the admin ports
# (3000/9090/9093/9095) off a network, set PHOENIX_BIND in .env to the address
# they should listen on (see .env.example); ufw only protects non-Docker ports (ssh).
ufw default deny incoming
ufw default allow outgoing
for p in 22 8080 3000 9090 9093 9095 30080; do ufw allow "$p/tcp"; done
ufw --force enable

if [ "${WITH_K3S:-0}" = "1" ]; then
  echo ">> k3s (lightweight Kubernetes)"
  curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="--write-kubeconfig-mode 644" sh -
  mkdir -p "/home/$OPERATOR/.kube" && cp /etc/rancher/k3s/k3s.yaml "/home/$OPERATOR/.kube/config"
  chown -R "$OPERATOR" "/home/$OPERATOR/.kube"
fi

echo ">> Done. Log out and back in (docker group), then: ./scripts/init.sh"
