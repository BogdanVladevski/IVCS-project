#!/usr/bin/env bash
# Operation Phoenix - controlled failure injection (chaos engineering).
# Each scenario breaks ONE thing; the Phoenix Responder must detect, diagnose,
# recover and verify without anyone touching the system.
#
#   ./chaos/chaos.sh               interactive menu
#   ./chaos/chaos.sh <scenario>    run one scenario and follow the responder
#   ./chaos/chaos.sh all           run every scenario in sequence (rehearsal)
set -euo pipefail
cd "$(dirname "$0")/.."
for tool in docker curl jq; do
  command -v "$tool" >/dev/null 2>&1 || { echo "'$tool' is required (Windows: winget install jqlang.jq, Linux: sudo apt install $tool)"; exit 1; }
done
[ -f .env ] || { echo "no .env: run ./scripts/init.sh first"; exit 1; }
# jq for Windows ends output lines with CRLF; strip the CR so string comparisons work.
jq() { command jq "$@" | tr -d '\r'; }
TOKEN=$(grep -E '^CHAOS_TOKEN=' .env | cut -d= -f2 | tr -d '
')
R=http://127.0.0.1:9095

api_chaos() {
  docker exec phoenix-api python -c "import urllib.request as u; print(u.urlopen(u.Request('http://127.0.0.1:8000/chaos/$1', method='POST', headers={'X-Chaos-Token':'$TOKEN'}), timeout=3).read().decode())"
}

declare -A DESC=(
  [crash]="S1  API process killed (SIGKILL)            -> start"
  [db-stop]="S2  Database container stopped             -> start; API incident correlated"
  [hang]="S3  API deadlock: requests never answer      -> restart"
  [oom]="S4  API memory leak until OOM kill           -> raise memory limit + restart"
  [pause]="S5  Web container frozen (docker pause)      -> unpause"
  [netsplit]="S6  API cut off from the backend network     -> reconnect network"
  [drift]="S7  Someone edits the live web config        -> restore baseline (before it breaks)"
  [bad-deploy]="S8  Broken config deployed + web restarted   -> restore baseline + restart"
  [delete]="S9  API container deleted (docker rm -f)     -> recreate from baseline spec"
  [cpu]="S10 CPU saturation for 60 s                 -> alert only (warning), no action"
)
ORDER=(crash db-stop hang oom pause netsplit drift bad-deploy delete cpu)

# Write a broken copy of the web config into the RUNNING config (runtime/web).
# On the Linux VM that file belongs to the responder (uid 10002), so sudo is
# needed; on Docker Desktop the bind mount is writable and sudo is not used.
write_broken_web_conf() {
  local out=runtime/web/default.conf
  if [ -w "$out" ]; then
    sed 's/listen 8080;/listen 8080 broken_by_hand;/' app/web/default.conf | tee "$out" >/dev/null
  else
    sed 's/listen 8080;/listen 8080 broken_by_hand;/' app/web/default.conf | sudo tee "$out" >/dev/null
  fi
}

inject() {
  case "$1" in
    crash)      docker kill phoenix-api ;;
    db-stop)    docker stop phoenix-db ;;
    hang)       api_chaos hang ;;
    oom)        api_chaos leak ;;
    pause)      docker pause phoenix-web ;;
    netsplit)   docker network disconnect phoenix-backend phoenix-api ;;
    drift)      write_broken_web_conf ;;
    bad-deploy) docker stop -t 2 phoenix-web
                write_broken_web_conf
                docker start phoenix-web || true ;;
    delete)     docker rm -f phoenix-api ;;
    cpu)        api_chaos "cpu?seconds=60" ;;
    *) echo "unknown scenario $1"; exit 1 ;;
  esac
}

follow() {  # print responder progress until a new incident is closed
  local before; before=$(curl -fs $R/incidents | jq -r '.recent[0].id // ""')
  local t0; t0=$(date +%s)
  while :; do
    local j; j=$(curl -fs $R/incidents) || { sleep 1; continue; }
    local act; act=$(echo "$j" | jq -r '.active[] | "\(.id)  \(.state)  \(.diagnosis.cause // "-")"')
    [ -n "$act" ] && printf '\r  %-70s' "$act"
    local last; last=$(echo "$j" | jq -r '.recent[0].id // ""')
    if [ -n "$last" ] && [ "$last" != "$before" ] && [ -z "$act" ]; then
      echo; echo "$j" | jq -r '.recent[0] | "  \(.id)\n  root cause : \(.diagnosis.cause)  (\(.diagnosis.summary))\n  actions    : \([.actions[].name] | join(", "))\n  outcome    : \(.state | ascii_upcase)   detect \(.metrics.mttd_seconds)s   recover \(.metrics.mttr_seconds)s\n  report     : reports/\(.id).md"'
      return
    fi
    (( $(date +%s) - t0 > 120 )) && { echo; echo "  no incident closed within 120 s"; return 1; }
    sleep 1
  done
}

run() {
  echo; echo "=== ${DESC[$1]}"
  inject "$1"
  if [ "$1" = cpu ]; then echo "  watch Grafana 'Container CPU' and Prometheus alerts (no auto-recovery for this one)"; return; fi
  follow
}

case "${1:-menu}" in
  menu)
    for k in "${ORDER[@]}"; do echo "  $k) ${DESC[$k]}"; done
    read -rp "scenario: " s; run "$s" ;;
  all)
    for k in "${ORDER[@]}"; do [ "$k" = cpu ] && continue; run "$k"; sleep 8; done ;;
  *) run "$1" ;;
esac
