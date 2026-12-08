#!/usr/bin/env bash
# Operation Phoenix - independent end-to-end verification (./phoenix.sh verify).
# Checks every layer the way a customer and an operator would; exits non-zero on any failure.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
for tool in docker curl jq; do
  command -v "$tool" >/dev/null 2>&1 || { echo "'$tool' is required (sudo apt install $tool)"; exit 2; }
done
pass=0; fail=0; skip=0
check() {  # check "<description>" <command...>
  local desc=$1; shift
  if "$@" >/dev/null 2>&1; then printf '  \e[32mPASS\e[0m  %s\n' "$desc"; pass=$((pass+1))
  else printf '  \e[31mFAIL\e[0m  %s\n' "$desc"; fail=$((fail+1)); fi
}
skipped() { printf '  \e[33mSKIP\e[0m  %s\n' "$*"; skip=$((skip+1)); }
running() { [ "$(docker inspect -f '{{.State.Status}}' "$1")" = running ]; }
healthy() { s=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$1"); [ "$s" = healthy ] || [ "$s" = none ]; }

echo "Containers"
for c in phoenix-web phoenix-api phoenix-db phoenix-responder phoenix-socket-proxy; do
  check "$c running and healthy" bash -c "$(declare -f running healthy); running $c && healthy $c"
done

echo "Networks"
check "api attached to phoenix-frontend + phoenix-backend" bash -c \
  "docker inspect -f '{{json .NetworkSettings.Networks}}' phoenix-api | grep -q phoenix-frontend && docker inspect -f '{{json .NetworkSettings.Networks}}' phoenix-api | grep -q phoenix-backend"
# Test the container, not "is anything listening on 5432": a PostgreSQL installed
# on the host itself would make that check fail.
check "db publishes no ports to the host" bash -c '[ -z "$(docker port phoenix-db)" ]'
check "phoenix-backend is an internal network (no route out)" bash -c '[ "$(docker network inspect -f "{{.Internal}}" phoenix-backend)" = true ]'

echo "Configuration"
check "web config matches the known-good copy (no drift)" cmp -s app/web/default.conf runtime/web/default.conf

echo "End-to-end: a customer using the shop"
check "shop home page" curl -fs http://127.0.0.1:8080/
check "service catalogue via web -> api -> db" bash -c "curl -fs http://127.0.0.1:8080/api/products | jq -e '.products | length > 0'"
check "place an order (write path)" bash -c \
  "curl -fs -X POST -H 'Content-Type: application/json' -d '{\"product_id\":1,\"quantity\":1}' http://127.0.0.1:8080/api/orders | jq -e .order_id"

echo "Self-healing"
check "Control Room page loads" curl -fs http://127.0.0.1:9095/
check "watchdog alive" curl -fs http://127.0.0.1:9095/health
check "no incident in progress" bash -c "curl -fs http://127.0.0.1:9095/api/status | jq -e '.active | length == 0'"
check "web, api, db reported healthy" bash -c \
  "curl -fs http://127.0.0.1:9095/api/status | jq -e '[.services[] | select(.kind==\"container\") | .status] | all(. == \"healthy\")'"
check "chaos buttons refuse non-JSON (CSRF guard)" bash -c \
  "[ \"\$(curl -s -o /dev/null -w '%{http_code}' -X POST http://127.0.0.1:9095/api/chaos/kill-api)\" = 415 ]"

echo "KVM backup VM"
if curl -fs http://127.0.0.1:9095/api/status | jq -e '.vm_available' >/dev/null 2>&1; then
  check "responder can reach libvirt" true
  check "backup-vm healthy (guest agent answers)" bash -c \
    "curl -fs http://127.0.0.1:9095/api/status | jq -e '.services[] | select(.name==\"backup-vm\") | .status == \"healthy\"'"
  check "known-good snapshot exists" bash -c "virsh -c qemu:///system snapshot-list phoenix-backup --name | grep -qx phoenix-baseline"
else
  skipped "libvirt not reachable from the responder (no KVM here, or the VM was not created)"
fi

echo "Backups"
if [ -f backups/status.json ]; then
  check "last backup succeeded" jq -e '.ok == true' backups/status.json
  check "last backup younger than 30 min" jq -e '(now - .last_backup_epoch) < 1800' backups/status.json
else
  skipped "no backup taken yet (./backup/backup.sh)"
fi

echo
echo "Result: $pass passed, $fail failed, $skip skipped"
[ "$fail" -eq 0 ]
