#!/usr/bin/env bash
# =============================================================================
#  Disaster-recovery drill: prove the backups actually work.
#
#   1. take a fresh backup and copy it to the VM
#   2. count the orders and services in the database
#   3. DISASTER: delete the shop's tables (like a bad script or ransomware)
#   4. show the shop is broken
#   5. restore from the copy on the backup VM, and time it
#   6. check the counts match and the shop works again
#   7. write a drill report (backups/drills/) and update the Control Room
#
#  ./backup/drill.sh          asks before deleting anything
#  ./backup/drill.sh --yes    no question (for the live demo)
#  ./backup/drill.sh --local  restore from the copy on this machine (rehearsal without the VM)
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")/.."
q() { docker exec phoenix-db psql -tA -U phoenix -d phoenix -c "$1"; }
step() { printf '\n\e[1;36m== %s\e[0m\n' "$*"; }

yes=no; from=vm
for arg in "$@"; do
  case $arg in --yes) yes=yes ;; --local) from=local ;; esac
done
if [ "$yes" != yes ]; then
  read -r -p "This deletes the shop's tables and restores them from the backup VM. Continue? (yes/no) " ok
  [ "$ok" = yes ] || { echo cancelled; exit 1; }
fi

step "1. Fresh backup to the VM"
./backup/backup.sh || [ "$from" = local ] || { echo "!! backup did not reach the VM: fix that first (or use --local)"; exit 1; }

step "2. What we have now"
orders=$(q 'SELECT count(*) FROM orders'); products=$(q 'SELECT count(*) FROM products')
echo "   orders: $orders   services in the catalogue: $products"

step "3. DISASTER: dropping the tables"
q 'DROP TABLE orders, products CASCADE' >/dev/null
t0=$(date +%s.%N)

step "4. The shop is broken"
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/products || true)
echo "   GET /api/products -> HTTP $code"

if [ "$from" = local ]; then
  step "5. Restoring from the copy on this machine"
  ./backup/restore.sh --local
else
  step "5. Restoring from the backup VM"
  ./backup/restore.sh
fi
t1=$(date +%s.%N)
secs=$(awk -v a="$t0" -v b="$t1" 'BEGIN { printf "%.1f", b - a }')

step "6. Checking"
orders2=$(q 'SELECT count(*) FROM orders'); products2=$(q 'SELECT count(*) FROM products')
code2=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/products || true)
echo "   orders: $orders2 (was $orders)   services: $products2 (was $products)   GET /api/products -> HTTP $code2"
result=FAILED
[ "$orders2" = "$orders" ] && [ "$products2" = "$products" ] && [ "$code2" = 200 ] && result=PASSED

step "7. Report"
mkdir -p backups/drills
report=backups/drills/DRILL-$(date +%Y%m%d-%H%M%S).md
cat > "$report" <<EOF
# Disaster-recovery drill - $(date '+%Y-%m-%d %H:%M:%S')

| | |
|---|---|
| Result | **$result** |
| Disaster | tables \`orders\` and \`products\` dropped |
| Restored from | $([ "$from" = vm ] && echo "newest backup on the KVM backup VM" || echo "local copy (rehearsal, VM not used)") |
| Time to restore | $secs s |
| Orders before / after | $orders / $orders2 |
| Services before / after | $products / $products2 |
| Shop during the disaster | HTTP $code |
| Shop after the restore | HTTP $code2 |
EOF
jq --arg at "$(date -Iseconds)" --arg result "$result" --argjson secs "$secs" --arg report "$(basename "$report")" --arg from "$from" \
  '. + {last_drill: {at: $at, result: $result, seconds: $secs, report: $report, from: $from}}' backups/status.json \
  > backups/status.json.part && mv backups/status.json.part backups/status.json
cat "$report"
[ "$result" = PASSED ]
