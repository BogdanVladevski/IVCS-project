#!/usr/bin/env bash
# Operation Phoenix - independent post-incident verification.
# Checks every layer the way a user and an operator would, and exits non-zero on any failure.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
for tool in docker curl jq; do
  command -v "$tool" >/dev/null 2>&1 || { echo "'$tool' is required (Windows: winget install jqlang.jq, Linux: sudo apt install $tool)"; exit 2; }
done
pass=0; fail=0
check() {  # check "<description>" <command...>
  local desc=$1; shift
  if "$@" >/dev/null 2>&1; then printf '  \e[32mPASS\e[0m  %s\n' "$desc"; pass=$((pass+1))
  else printf '  \e[31mFAIL\e[0m  %s\n' "$desc"; fail=$((fail+1)); fi
}
running() { [ "$(docker inspect -f '{{.State.Status}}' "$1")" = running ]; }
healthy() { s=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$1"); [ "$s" = healthy ] || [ "$s" = none ]; }

echo "Containers"
for c in phoenix-web phoenix-api phoenix-db phoenix-cache phoenix-responder phoenix-prometheus phoenix-alertmanager; do
  check "$c running and healthy" bash -c "$(declare -f running healthy); running $c && healthy $c"
done

echo "Networks"
check "api attached to phoenix-frontend + phoenix-backend" bash -c \
  "docker inspect -f '{{json .NetworkSettings.Networks}}' phoenix-api | grep -q phoenix-frontend && docker inspect -f '{{json .NetworkSettings.Networks}}' phoenix-api | grep -q phoenix-backend"
# Test the container, not "is anything listening on 5432": a PostgreSQL installed
# on the host itself (common on Windows laptops) would make that check fail.
check "db publishes no ports to the host" bash -c '[ -z "$(docker port phoenix-db)" ]'
check "phoenix-backend is an internal network (no route out)" bash -c '[ "$(docker network inspect -f "{{.Internal}}" phoenix-backend)" = true ]'

echo "Configuration"
check "web config matches baseline (no drift)" cmp -s app/web/default.conf runtime/web/default.conf

echo "End-to-end business transaction"
check "shop home page" curl -fs http://127.0.0.1:8080/
check "API ready (db + cache reachable)" docker exec phoenix-api python -c \
  "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/ready', timeout=3)"
check "product list via web -> api -> db/cache" bash -c "curl -fs http://127.0.0.1:8080/api/products | jq -e '.products | length > 0'"
check "place an order (write path)" bash -c \
  "curl -fs -X POST -H 'Content-Type: application/json' -d '{\"product_id\":1,\"quantity\":1}' http://127.0.0.1:8080/api/orders | jq -e .order_id"

echo "Monitoring"
check "Prometheus: all targets up" bash -c \
  "curl -fs http://127.0.0.1:9090/api/v1/targets | jq -e '[.data.activeTargets[].health] | all(. == \"up\")'"
check "no firing critical alerts" bash -c \
  "curl -fs http://127.0.0.1:9093/api/v2/alerts | jq -e '[.[] | select(.labels.severity==\"critical\" and .status.state==\"active\")] | length == 0'"
check "responder: no active incidents" bash -c "curl -fs http://127.0.0.1:9095/incidents | jq -e '.active | length == 0'"

echo
echo "Result: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
