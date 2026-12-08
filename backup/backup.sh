#!/usr/bin/env bash
# =============================================================================
#  Back up the shop database to the KVM backup VM.
#
#   1. pg_dump inside the db container  -> backups/files/phoenix-<time>.sql.gz
#   2. test the gzip file is complete   (gzip -t)
#   3. copy all backup files to the VM  (rsync over SSH, into /backups)
#   4. write backups/status.json        (shown in the Control Room)
#
#  Run by hand, or every 10 minutes by the systemd timer (install-timer.sh).
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."
KEEP_LOCAL=10                                  # newest backups kept on this machine
VM_SH=./vm/phoenix-vm.sh
SSH_OPTS=(-i vm/.ssh/id_ed25519 -o StrictHostKeyChecking=accept-new
          -o UserKnownHostsFile=vm/.ssh/known_hosts -o ConnectTimeout=5 -o BatchMode=yes)

mkdir -p backups/files
stamp=$(date +%Y%m%d-%H%M%S)
file=backups/files/phoenix-$stamp.sql.gz

echo ">> 1/4 Dumping the database (pg_dump)"
docker exec phoenix-db pg_dump -U phoenix --clean --if-exists phoenix | gzip -9 > "$file.part"
mv "$file.part" "$file"

echo ">> 2/4 Checking the file is not corrupt (gzip -t)"
gzip -t "$file"
size=$(stat -c %s "$file")
# keep only the newest $KEEP_LOCAL local copies
ls -1t backups/files/phoenix-*.sql.gz | tail -n +$((KEEP_LOCAL + 1)) | xargs -r rm -f

echo ">> 3/4 Copying to the backup VM"
ok=true; error=""; count_on_vm=null
ip=$("$VM_SH" ip 2>/dev/null || true)
if [ -z "$ip" ]; then
  ok=false; error="backup VM not running: kept on this machine only"
elif ! rsync -a -e "ssh ${SSH_OPTS[*]}" backups/files/ "phoenix@$ip:/backups/" 2>/tmp/phoenix-rsync.err; then
  ok=false; error="copy to VM failed: $(head -c 200 /tmp/phoenix-rsync.err)"
else
  count_on_vm=$(ssh "${SSH_OPTS[@]}" "phoenix@$ip" 'ls /backups/*.sql.gz | wc -l')
fi
[ "$ok" = true ] && echo "   copied to phoenix@$ip:/backups ($count_on_vm backups on the VM)" || echo "!! $error"

echo ">> 4/4 Writing backups/status.json"
schedule=""
if systemctl --user is-active --quiet phoenix-backup.timer 2>/dev/null; then
  schedule="every 10 min (systemd timer, next: $(systemctl --user show phoenix-backup.timer -p NextElapseUSecRealtime --value))"
fi
prev='{}'; [ -f backups/status.json ] && prev=$(cat backups/status.json)
echo "$prev" | jq --arg at "$(date -Iseconds)" --argjson epoch "$(date +%s)" --arg file "$(basename "$file")" --argjson size "$size" \
  --argjson ok "$ok" --arg error "$error" --argjson count "$count_on_vm" --arg schedule "$schedule" --arg ip "$ip" \
  '. + {last_backup: $at, last_backup_epoch: $epoch, file: $file, size_bytes: $size, ok: $ok, error: $error,
        count_on_vm: $count, vm_ip: $ip, schedule: (if $schedule == "" then null else $schedule end)}' \
  > backups/status.json.part
mv backups/status.json.part backups/status.json
echo "   done: $(basename "$file") ($((size / 1024)) KB)"
[ "$ok" = true ]
