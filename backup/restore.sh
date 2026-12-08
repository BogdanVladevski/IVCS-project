#!/usr/bin/env bash
# =============================================================================
#  Restore the shop database from a backup.
#
#    ./backup/restore.sh              newest backup, fetched FROM THE VM (proves the VM copy works)
#    ./backup/restore.sh --local      newest backup on this machine
#    ./backup/restore.sh FILE.sql.gz  a specific file
#
#  The dump was made with --clean, so restoring replaces the tables.
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."
SSH_OPTS=(-i vm/.ssh/id_ed25519 -o StrictHostKeyChecking=accept-new
          -o UserKnownHostsFile=vm/.ssh/known_hosts -o ConnectTimeout=5 -o BatchMode=yes)

src=${1:-}
if [ -z "$src" ]; then
  ip=$(./vm/phoenix-vm.sh ip 2>/dev/null || true)
  [ -n "$ip" ] || { echo "!! backup VM not running (use --local to restore the local copy)"; exit 1; }
  latest=$(ssh "${SSH_OPTS[@]}" "phoenix@$ip" 'ls -1t /backups/*.sql.gz | head -1')
  [ -n "$latest" ] || { echo "!! no backups on the VM"; exit 1; }
  mkdir -p backups/restore
  src=backups/restore/$(basename "$latest")
  echo ">> Fetching $latest from the backup VM ($ip)"
  scp -q "${SSH_OPTS[@]}" "phoenix@$ip:$latest" "$src"
elif [ "$src" = --local ]; then
  src=$(ls -1t backups/files/phoenix-*.sql.gz 2>/dev/null | head -1)
  [ -n "$src" ] || { echo "!! no local backups"; exit 1; }
fi

gzip -t "$src"
echo ">> Restoring $(basename "$src") into the database"
gunzip -c "$src" | docker exec -i phoenix-db psql -q -U phoenix -d phoenix -v ON_ERROR_STOP=1 >/dev/null
echo ">> Restored. Orders in the database: $(docker exec phoenix-db psql -tA -U phoenix -d phoenix -c 'SELECT count(*) FROM orders')"
