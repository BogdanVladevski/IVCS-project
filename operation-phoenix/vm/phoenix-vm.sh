#!/usr/bin/env bash
# =============================================================================
#  The backup server: a KVM virtual machine managed with libvirt (virsh).
#
#    ./vm/phoenix-vm.sh create        download Ubuntu 24.04 cloud image, build + boot the VM (~3 min)
#    ./vm/phoenix-vm.sh status        state, resources, guest agent, IP
#    ./vm/phoenix-vm.sh info          ask the guest OS about itself (through the guest agent)
#    ./vm/phoenix-vm.sh stats         live CPU / memory / disk / network counters (virsh domstats)
#    ./vm/phoenix-vm.sh start|stop    boot / clean shutdown
#    ./vm/phoenix-vm.sh kill          pull the plug (virsh destroy)
#    ./vm/phoenix-vm.sh freeze|unfreeze   pause / resume the whole VM
#    ./vm/phoenix-vm.sh snapshot [name]   take a snapshot (default: phoenix-baseline)
#    ./vm/phoenix-vm.sh snapshots     list snapshots
#    ./vm/phoenix-vm.sh revert [name] go back to a snapshot
#    ./vm/phoenix-vm.sh mem <MB>      change RAM while the VM runs (balloon, 512-2048)
#    ./vm/phoenix-vm.sh cpus <N>      change vCPUs while the VM runs (1-4)
#    ./vm/phoenix-vm.sh ip | ssh      the VM's address / log in
#    ./vm/phoenix-vm.sh delete        remove the VM and its disk (asks first)
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

VM=phoenix-backup
SNAP=phoenix-baseline
POOL=/var/lib/libvirt/images                    # libvirt's default image folder
BASE_URL=https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img
BASE=$POOL/noble-server-cloudimg-amd64.img
DISK=$POOL/$VM.qcow2
SEED=$POOL/$VM-seed.iso
KEY=.ssh/id_ed25519
export LIBVIRT_DEFAULT_URI=qemu:///system
V() { virsh "$@"; }

say()  { printf '\e[1;36m>> %s\e[0m\n' "$*"; }
warn() { printf '\e[1;33m!! %s\e[0m\n' "$*" >&2; }
exists() { V dominfo "$VM" >/dev/null 2>&1; }
need()  { exists || { warn "VM $VM does not exist: ./vm/phoenix-vm.sh create"; exit 1; }; }
state() { V domstate "$VM" 2>/dev/null | head -1; }

agent_ok() { V qemu-agent-command "$VM" '{"execute":"guest-ping"}' --timeout 3 >/dev/null 2>&1; }
wait_agent() {   # wait_agent <seconds>
  for _ in $(seq 1 "$1"); do agent_ok && return 0; sleep 1; done
  return 1
}
vm_ip() {
  { V domifaddr "$VM" 2>/dev/null; V domifaddr "$VM" --source agent 2>/dev/null; } |
    awk '/ipv4/ {split($4, a, "/"); if (a[1] !~ /^127\./) {print a[1]; exit}}'
}
SSH_OPTS=(-i "$KEY" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=.ssh/known_hosts -o ConnectTimeout=5)

cmd_create() {
  exists && { say "VM $VM already exists"; cmd_status; return; }
  [ -e /dev/kvm ] || warn "/dev/kvm missing: the VM will be very slow (enable VT-x/AMD-V in the BIOS)"
  mkdir -p .ssh && chmod 700 .ssh
  [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -C phoenix-backup -f "$KEY"

  if ! sudo test -f "$BASE"; then
    say "Downloading the Ubuntu 24.04 cloud image (~600 MB, only once)"
    sudo curl -fL --progress-bar -o "$BASE.part" "$BASE_URL" && sudo mv "$BASE.part" "$BASE"
  fi

  say "Creating a 10 GB copy-on-write disk on top of the cloud image (qemu-img)"
  sudo qemu-img create -q -f qcow2 -F qcow2 -b "$BASE" "$DISK" 10G

  say "Writing the first-boot settings (cloud-init): user, SSH key, guest agent"
  local tmp; tmp=$(mktemp -d)
  cat > "$tmp/user-data" <<EOF
#cloud-config
hostname: phoenix-backup
users:
  - name: phoenix
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - $(cat "$KEY.pub")
ssh_pwauth: false
package_update: true
packages: [qemu-guest-agent]
runcmd:
  - systemctl enable --now qemu-guest-agent
  - install -d -o phoenix -g phoenix -m 0750 /backups
EOF
  printf 'instance-id: %s\nlocal-hostname: phoenix-backup\n' "$VM" > "$tmp/meta-data"
  cloud-localds "$tmp/seed.iso" "$tmp/user-data" "$tmp/meta-data"
  sudo mv "$tmp/seed.iso" "$SEED"; rm -rf "$tmp"

  say "Defining and booting the VM (virt-install): 2 vCPU (max 4), 1 GB RAM (max 2 GB)"
  virt-install --name "$VM" \
    --osinfo linux2022 \
    --vcpus 2,maxvcpus=4 \
    --memory 1024,maxmemory=2048 \
    --disk "path=$DISK,format=qcow2,bus=virtio" \
    --disk "path=$SEED,device=cdrom" \
    --network network=default,model=virtio \
    --channel unix,target.type=virtio,target.name=org.qemu.guest_agent.0 \
    --graphics none --noautoconsole --import

  say "Waiting for the guest OS to boot and install the guest agent (up to 5 min)"
  wait_agent 300 || { warn "guest agent did not answer: check 'virsh console $VM'"; exit 1; }

  say "Removing the first-boot disk and restarting cleanly"
  V shutdown "$VM" >/dev/null
  for _ in $(seq 1 60); do [ "$(state)" = "shut off" ] && break; sleep 1; done
  local cd; cd=$(V domblklist "$VM" --details | awk '$2=="cdrom" {print $3}')
  [ -n "$cd" ] && V detach-disk "$VM" "$cd" --config >/dev/null
  sudo rm -f "$SEED"
  V start "$VM" >/dev/null
  wait_agent 120 || { warn "guest agent did not come back"; exit 1; }
  V autostart "$VM" >/dev/null

  say "Taking the known-good snapshot '$SNAP' (the responder reverts to it if repairs fail)"
  V snapshot-create-as "$VM" "$SNAP" "known good: freshly installed backup server" --atomic >/dev/null
  cmd_status
  say "Backup VM ready. The Control Room shows it as 'backup-vm' within a few seconds."
}

cmd_status() {
  need
  V dominfo "$VM" | grep -E '^(Name|State|CPU\(s\)|Max memory|Used memory|Autostart)'
  printf 'Guest agent:    %s\n' "$(agent_ok && echo answering || echo 'NOT answering')"
  printf 'IP address:     %s\n' "$(vm_ip || true)"
  printf 'Snapshots:      %s\n' "$(V snapshot-list "$VM" --name 2>/dev/null | xargs)"
}

cmd_info() {
  need
  say "Guest OS (asked through the QEMU guest agent - no network, no SSH)"
  V qemu-agent-command "$VM" '{"execute":"guest-get-osinfo"}' --pretty
  V qemu-agent-command "$VM" '{"execute":"guest-get-host-name"}' --pretty
  V domfsinfo "$VM" 2>/dev/null || true
}

cmd_stats() {
  need
  V domstats "$VM" --state --cpu-total --balloon --vcpu --interface --block
}

cmd_snapshot() { need; V snapshot-create-as "$VM" "${1:-$SNAP}" --atomic; }
cmd_revert()   { need; V snapshot-revert "$VM" "${1:-$SNAP}" --running; say "reverted to ${1:-$SNAP}"; }

cmd_mem() {
  need; local mb=${1:?usage: mem <MB> (512-2048)}
  V setmem "$VM" "${mb}M" --live
  say "RAM is now ${mb} MB (live, no reboot)"; V dominfo "$VM" | grep -E 'memory'
}

cmd_cpus() {
  need; local n=${1:?usage: cpus <N> (1-4)}
  # Adding vCPUs works live; removing them needs the guest to cooperate (guest agent).
  if V setvcpus "$VM" "$n" --live 2>/dev/null || V setvcpus "$VM" "$n" --live --guest; then
    say "vCPUs now: $n"
  fi
  V vcpucount "$VM"
}

cmd_delete() {
  exists || { say "nothing to delete"; return; }
  warn "This deletes the VM $VM, its snapshots and its disk (all backups stored in it)."
  read -r -p "Type 'yes' to continue: " ok
  [ "$ok" = yes ] || { echo cancelled; exit 1; }
  V destroy "$VM" >/dev/null 2>&1 || true
  V undefine "$VM" --snapshots-metadata --remove-all-storage
  sudo rm -f "$SEED"
  say "VM deleted (the downloaded cloud image is kept for next time: $BASE)"
}

case "${1:-help}" in
  create)    cmd_create ;;
  status)    cmd_status ;;
  info)      cmd_info ;;
  stats)     cmd_stats ;;
  start)     need; V start "$VM"; wait_agent 120 && say "guest agent answering" ;;
  stop)      need; V shutdown "$VM" ;;
  kill)      need; V destroy "$VM" ;;
  freeze)    need; V suspend "$VM" ;;
  unfreeze)  need; V resume "$VM" ;;
  snapshot)  cmd_snapshot "${2:-}" ;;
  snapshots) need; V snapshot-list "$VM" ;;
  revert)    cmd_revert "${2:-}" ;;
  mem)       cmd_mem "${2:-}" ;;
  cpus)      cmd_cpus "${2:-}" ;;
  ip)        need; vm_ip ;;
  ssh)       need; shift; exec ssh "${SSH_OPTS[@]}" "phoenix@$(vm_ip)" "$@" ;;
  delete)    cmd_delete ;;
  *)         sed -n '3,19p' "$0" | sed 's/^#//' ;;
esac
