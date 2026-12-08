#!/usr/bin/env bash
# Operation Phoenix - Tier-3 recovery and VM management (run on the HOST).
#
#   ./vm/snapshot.sh take [name]        live snapshot (default name: phoenix-baseline)
#   ./vm/snapshot.sh list
#   ./vm/snapshot.sh restore [name]     power off -> restore -> boot headless
#   ./vm/snapshot.sh clone <new-name>   full clone (e.g. a test copy of production)
#   ./vm/snapshot.sh export [file.ova]  OVA appliance for offline migration to another host
#
# When the responder escalates (automatic recovery failed), restoring the
# baseline snapshot brings the whole server back to a known-good state.
set -euo pipefail
# VBoxManage is not on PATH in Git Bash on Windows: fall back to the default install folder.
if ! command -v VBoxManage >/dev/null 2>&1; then
  for d in "${VBOX_MSI_INSTALL_PATH:-}" "/c/Program Files/Oracle/VirtualBox" "/Applications/VirtualBox.app/Contents/MacOS"; do
    if [ -n "$d" ] && { [ -x "$d/VBoxManage.exe" ] || [ -x "$d/VBoxManage" ]; }; then PATH="$PATH:$d"; break; fi
  done
  command -v VBoxManage >/dev/null 2>&1 || { echo "VBoxManage not found: install VirtualBox 7.x or add it to PATH"; exit 1; }
fi
VM=${VM_NAME:-phoenix-vm}
NAME=${2:-phoenix-baseline}

case "${1:-}" in
  take)
    VBoxManage snapshot "$VM" take "$NAME" --live \
      --description "Operation Phoenix known-good state $(date -u +%FT%TZ)"
    ;;
  list)
    VBoxManage snapshot "$VM" list --details
    ;;
  restore)
    start=$(date +%s)
    VBoxManage controlvm "$VM" poweroff 2>/dev/null || true
    sleep 3
    VBoxManage snapshot "$VM" restore "$NAME"
    VBoxManage startvm "$VM" --type headless
    echo "Waiting for the shop to answer on http://127.0.0.1:8080 ..."
    for _ in $(seq 1 150); do curl -fs -o /dev/null http://127.0.0.1:8080/healthz && break; sleep 2; done
    echo "Tier-3 recovery complete in $(( $(date +%s) - start )) s"
    ;;
  clone)
    VBoxManage clonevm "$VM" --name "${2:?new VM name}" --register --mode machine
    echo "Clone registered. Change its NAT port forwards before running both at once."
    ;;
  export)
    VBoxManage export "$VM" --output "${2:-phoenix-vm.ova}" --ovf20 \
      --vsys 0 --product "Operation Phoenix" --version 1.0
    ;;
  *)
    sed -n '2,12p' "$0"; exit 1
    ;;
esac
