#!/usr/bin/env bash
# =============================================================================
#  Operation Phoenix - one command for everything.
#
#    ./phoenix.sh install   install Docker + KVM/libvirt on Ubuntu 24.04 (once, needs sudo)
#    ./phoenix.sh up        create .env, build and start the 5 containers
#    ./phoenix.sh status    containers, VM, backups at a glance
#    ./phoenix.sh verify    run every check (exit code 0 = all good)
#    ./phoenix.sh logs      follow the responder's log (what it detects and does)
#    ./phoenix.sh down      stop the containers (data is kept)
#    ./phoenix.sh reset     stop AND delete the database volume (asks first)
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

say()  { printf '\e[1;36m>> %s\e[0m\n' "$*"; }
warn() { printf '\e[1;33m!! %s\e[0m\n' "$*"; }

# Set KEY=VALUE in .env (replace the line or append it).
set_env() {
  if grep -q "^$1=" .env; then sed -i.bak "s|^$1=.*|$1=$2|" .env && rm -f .env.bak
  else echo "$1=$2" >> .env; fi
}

prepare_env() {
  rnd() { head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 20; }
  if [ ! -f .env ]; then
    sed -e "s/change-me-db/$(rnd)/" -e "s/change-me-chaos/$(rnd)/" .env.example > .env
    say "Created .env with random passwords"
  fi
  # .env files from the old 12-container version: drop what no longer exists.
  sed -i.bak -e '/^COMPOSE_FILE=/d' -e '/^COMPOSE_PATH_SEPARATOR=/d' -e '/^GRAFANA_ADMIN_PASSWORD=/d' \
      -e '/Added by scripts\/init.sh/d' .env && rm -f .env.bak
  set_env PHOENIX_UID "$(id -u)"
  set_env PHOENIX_GID "$(id -g)"
  set_env LIBVIRT_GID "$(getent group libvirt 2>/dev/null | cut -d: -f3 || true)"
  grep -q '^PHOENIX_BIND=' .env || set_env PHOENIX_BIND 127.0.0.1
  chmod 600 .env
}

cmd_install() {
  [ -r /etc/os-release ] && . /etc/os-release
  [ "${ID:-}" = ubuntu ] || warn "This installer is written for Ubuntu 24.04 (found: ${PRETTY_NAME:-unknown})."
  say "Installing Docker, KVM/libvirt and tools (sudo)"
  sudo apt-get update
  sudo apt-get install -y docker.io docker-compose-v2 qemu-kvm libvirt-daemon-system libvirt-clients \
       virtinst cloud-image-utils jq curl
  sudo usermod -aG docker,libvirt,kvm "$USER"
  sudo systemctl enable --now docker libvirtd
  # The default libvirt network (192.168.122.0/24) gives the backup VM its address.
  sudo virsh net-autostart default >/dev/null 2>&1 || true
  sudo virsh net-start default >/dev/null 2>&1 || true
  if [ -e /dev/kvm ]; then say "KVM hardware acceleration: available"
  else warn "/dev/kvm missing: enable virtualization (VT-x / AMD-V) in the BIOS"; fi
  echo
  say "Done. LOG OUT AND BACK IN (or reboot) so your user is in the docker and libvirt groups."
  echo "   Then:  ./phoenix.sh up   and   ./vm/phoenix-vm.sh create"
}

cmd_up() {
  command -v docker >/dev/null || { warn "Docker is missing: run ./phoenix.sh install"; exit 1; }
  prepare_env
  mkdir -p runtime/web reports backups
  [ -f runtime/web/default.conf ] || cp app/web/default.conf runtime/web/default.conf
  chmod 0644 runtime/web/default.conf            # nginx (uid 101) only needs to read it
  say "Building and starting the containers"
  docker compose up -d --build
  say "Waiting until every container is healthy"
  local bad=1
  for _ in $(seq 1 60); do
    bad=$(docker compose ps -a --format '{{.Name}} {{.State}} {{.Health}}' |
          awk '$2!="running" || ($3!="" && $3!="healthy")' | wc -l)
    [ "$bad" -eq 0 ] && break
    sleep 3
  done
  docker compose ps
  [ "$bad" -eq 0 ] || warn "$bad container(s) not healthy yet: docker compose logs <service>"
  cat <<EOF

  Operation Phoenix is running
  ---------------------------------------------------------
   Control Room   http://localhost:9095     <- open this on the projector
   Phoenix Shop   http://localhost:8080
  ---------------------------------------------------------
   Backup VM:     ./vm/phoenix-vm.sh create   (first time only, ~3 min)
   Backups:       ./backup/backup.sh          ./backup/install-timer.sh
   Check:         ./phoenix.sh verify
EOF
}

cmd_status() {
  say "Containers"
  docker compose ps --format 'table {{.Name}}\t{{.State}}\t{{.Health}}\t{{.Ports}}'
  say "Live resource usage (docker stats)"
  # shellcheck disable=SC2046  # one argument per container id, on purpose
  docker stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.PIDs}}' \
    $(docker compose ps -q) 2>/dev/null || true
  say "Backup VM (KVM)"
  if command -v virsh >/dev/null; then
    virsh -c qemu:///system list --all 2>/dev/null | sed -n '1,2p;/phoenix/p' || true
  else
    echo "   virsh not installed"
  fi
  say "Backups"
  if [ -f backups/status.json ] && command -v jq >/dev/null; then
    jq -r '"   last backup: \(.last_backup)  file: \(.file)  on VM: \(.count_on_vm)"' backups/status.json
  else
    echo "   no backup yet (./backup/backup.sh)"
  fi
}

cmd_reset() {
  warn "This stops everything and DELETES the database volume (all orders)."
  read -r -p "Type 'yes' to continue: " ok
  [ "$ok" = yes ] || { echo "cancelled"; exit 1; }
  docker compose down -v --remove-orphans
  rm -f runtime/web/default.conf
  say "Reset done. ./phoenix.sh up starts fresh."
}

case "${1:-help}" in
  install) cmd_install ;;
  up)      cmd_up ;;
  down)    docker compose down --remove-orphans ;;
  status)  cmd_status ;;
  verify)  exec ./scripts/verify.sh ;;
  logs)    docker compose logs -f --tail 30 responder ;;
  reset)   cmd_reset ;;
  *)       sed -n '3,12p' "$0" | sed 's/^#//' ;;
esac
