#!/usr/bin/env bash
# Operation Phoenix - create the Ubuntu Server VM on the HOST with VirtualBox (Type 2 hypervisor).
# Runs on Linux, macOS or Windows (Git Bash). Requires VirtualBox 7.x and an Ubuntu Server 24.04 ISO.
#
#   ./vm/create-vm.sh /path/to/ubuntu-24.04-live-server-amd64.iso
#
# Networking (Week 9):
#   NIC1  NAT        - internet access for apt/docker pulls + port forwards to the host
#   NIC2  Host-only  - stable private address (192.168.56.x) for SSH and the demo
#
# Optional: NESTED_VIRT=1 enables nested VT-x/AMD-V. Off by default: Docker and
# k3s inside the guest do not need it, and VirtualBox cannot offer it when it
# runs on top of Hyper-V (Windows with WSL2 / Docker Desktop / VBS enabled).
set -euo pipefail
# VBoxManage is not on PATH in Git Bash on Windows: fall back to the default install folder.
if ! command -v VBoxManage >/dev/null 2>&1; then
  for d in "${VBOX_MSI_INSTALL_PATH:-}" "/c/Program Files/Oracle/VirtualBox" "/Applications/VirtualBox.app/Contents/MacOS"; do
    if [ -n "$d" ] && { [ -x "$d/VBoxManage.exe" ] || [ -x "$d/VBoxManage" ]; }; then PATH="$PATH:$d"; break; fi
  done
  command -v VBoxManage >/dev/null 2>&1 || { echo "VBoxManage not found: install VirtualBox 7.x or add it to PATH"; exit 1; }
fi

VM=${VM_NAME:-phoenix-vm}
ISO=${1:?usage: $0 <ubuntu-server.iso>}
CPUS=${CPUS:-4}
RAM_MB=${RAM_MB:-6144}
DISK_MB=${DISK_MB:-40960}
USER_NAME=${VM_USER:-phoenix}
USER_PASS=${VM_PASS:-ChangeMe-Phoenix1}
BASE="$(VBoxManage list systemproperties | awk -F': +' '/Default machine folder/{print $2}' | tr -d '\r')"
DISK="$BASE/$VM/$VM.vdi"

echo ">> Creating VM $VM ($CPUS vCPU, $RAM_MB MB RAM, $((DISK_MB / 1024)) GB disk)"
VBoxManage createvm --name "$VM" --ostype Ubuntu_64 --register
VBoxManage modifyvm "$VM" \
  --cpus "$CPUS" --memory "$RAM_MB" --vram 16 \
  --ioapic on --nested-hw-virt "$([ "${NESTED_VIRT:-0}" = 1 ] && echo on || echo off)" --paravirtprovider kvm \
  --graphicscontroller vmsvga --audio-enabled off --usb off \
  --boot1 disk --boot2 dvd --boot3 none --boot4 none

# Disk: dynamically allocated VDI on a SATA controller
VBoxManage createmedium disk --filename "$DISK" --size "$DISK_MB" --format VDI --variant Standard
VBoxManage storagectl "$VM" --name SATA --add sata --controller IntelAhci --portcount 2
VBoxManage storageattach "$VM" --storagectl SATA --port 0 --device 0 --type hdd --medium "$DISK"

# NIC1: NAT with port forwarding  host:port -> guest:port
VBoxManage modifyvm "$VM" --nic1 nat
for rule in "ssh,tcp,,2222,,22" "shop,tcp,,8080,,8080" "grafana,tcp,,3000,,3000" \
            "prometheus,tcp,,9090,,9090" "alertmanager,tcp,,9093,,9093" \
            "responder,tcp,,9095,,9095" "k8s-shop,tcp,,30080,,30080"; do
  VBoxManage modifyvm "$VM" --natpf1 "$rule"
done

# NIC2: host-only network. Reuse the first existing host-only interface
# ("vboxnet0" on Linux/macOS, "VirtualBox Host-Only Ethernet Adapter" on
# Windows); create one only if there is none.
first_hostonly() { VBoxManage list hostonlyifs | awk -F': +' '/^Name:/{print $2; exit}' | tr -d '\r'; }
HOSTONLY=$(first_hostonly)
if [ -z "$HOSTONLY" ]; then
  VBoxManage hostonlyif create
  HOSTONLY=$(first_hostonly)
  VBoxManage hostonlyif ipconfig "$HOSTONLY" --ip 192.168.56.1 --netmask 255.255.255.0
fi
echo ">> Host-only adapter: $HOSTONLY"
VBoxManage modifyvm "$VM" --nic2 hostonly --hostonlyadapter2 "$HOSTONLY"

echo ">> Unattended Ubuntu install (user: $USER_NAME)"
VBoxManage unattended install "$VM" \
  --iso="$ISO" --user="$USER_NAME" --password="$USER_PASS" --full-user-name="Phoenix Operator" \
  --hostname="$VM.local" --locale=en_US --time-zone=Europe/Skopje \
  --install-additions --start-vm=headless

cat <<EOF

VM is installing in the background (10-15 min). Then:
  ssh -p 2222 $USER_NAME@127.0.0.1          # via NAT port forward
  # copy the project WITHOUT the laptop's .env / runtime / reports (init.sh creates fresh ones in the VM)
  tar --exclude=./.env --exclude=./runtime --exclude=./reports --exclude=./security/results -cf - .     | ssh -p 2222 $USER_NAME@127.0.0.1 'mkdir -p operation-phoenix/reports && tar -xf - -C operation-phoenix'
  ssh -p 2222 $USER_NAME@127.0.0.1 'cd operation-phoenix && sudo ./vm/provision.sh'
  ./vm/snapshot.sh take phoenix-baseline     # Tier-3 recovery point
EOF
