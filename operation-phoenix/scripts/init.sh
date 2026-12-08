#!/usr/bin/env bash
# Operation Phoenix - first start.
# Creates .env with random secrets, prepares runtime config, builds and starts the stack.
#   Linux / Ubuntu VM : the normal path (docker-compose.yml)
#   Docker Desktop    : Windows (Git Bash) or macOS, adds docker-compose.desktop.yml
set -euo pipefail
cd "$(dirname "$0")/.."

for tool in docker curl; do
  command -v "$tool" >/dev/null 2>&1 || { echo "!! '$tool' is required"; exit 1; }
done
# jq is not needed here, but verify.sh and chaos.sh need it.
command -v jq >/dev/null 2>&1 || echo "!! warning: install jq before running verify.sh / chaos.sh (Linux: sudo apt install jq, Windows: winget install jqlang.jq, macOS: brew install jq)"

case "$(uname -s)" in
  Linux*) PLATFORM=linux ;;
  *)      PLATFORM=desktop ;;   # MINGW*/MSYS*/CYGWIN* (Windows) or Darwin (macOS)
esac

if [ ! -f .env ]; then
  rnd() { head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 20; }
  sed -e "s/change-me-db/$(rnd)/" -e "s/change-me-grafana/$(rnd)/" -e "s/change-me-chaos/$(rnd)/" \
      .env.example > .env
  # Laptop: keep the admin ports on localhost (not reachable from the Wi-Fi).
  [ "$PLATFORM" = desktop ] && sed -i.bak -e 's/^PHOENIX_BIND=.*/PHOENIX_BIND=127.0.0.1/' .env && rm -f .env.bak
  chmod 600 .env
  echo ">> Created .env with random passwords ($PLATFORM)"
fi
if [ "$PLATFORM" = desktop ] && ! grep -q '^COMPOSE_FILE=' .env; then
  # Every plain "docker compose" command (also the ones in DEMO.md) now picks up the override.
  printf '%s\n' "# Added by scripts/init.sh (Docker Desktop)" \
    "COMPOSE_FILE=docker-compose.yml:docker-compose.desktop.yml" "COMPOSE_PATH_SEPARATOR=:" >> .env
fi

# Running copy of the web config (the responder restores it from app/web/default.conf on drift)
mkdir -p runtime/web reports
[ -f runtime/web/default.conf ] || cp app/web/default.conf runtime/web/default.conf
if [ "$PLATFORM" = linux ]; then
  # responder runs as uid 10002 (group 101 = nginx): it must write the config and reports
  sudo chown -R 10002:101 runtime/web reports
  sudo chmod 0775 runtime/web reports
  sudo chmod 0644 runtime/web/default.conf
else
  # Docker Desktop bind mounts are writable by every container user: no chown needed.
  echo ">> Docker Desktop detected: skipping chown (not needed), using docker-compose.desktop.yml"
fi

docker compose up -d --build
echo ">> Waiting for all services to become healthy..."
unhealthy=1
for _ in $(seq 1 60); do
  unhealthy=$(docker compose ps -a --format '{{.Name}} {{.State}} {{.Health}}' | awk '$2!="running" || ($3!="" && $3!="healthy")' | wc -l)
  [ "$unhealthy" -eq 0 ] && break
  sleep 3
done
docker compose ps
[ "$unhealthy" -eq 0 ] || echo "!! $unhealthy container(s) not healthy after 3 minutes: check 'docker compose ps' and 'docker compose logs <service>'"

IP=$(hostname -I 2>/dev/null | awk '{print $1}') || true
IP=${IP:-localhost}
GPASS=$(grep '^GRAFANA_ADMIN_PASSWORD=' .env | cut -d= -f2 | tr -d '\r')
cat <<EOF

 Operation Phoenix is running
 ----------------------------------------------------------------
  Phoenix Shop        http://$IP:8080
  Grafana             http://$IP:3000   (admin / $GPASS)
  Prometheus          http://$IP:9090
  Alertmanager        http://$IP:9093
  Responder           http://$IP:9095/incidents
 ----------------------------------------------------------------
  Break something:    ./chaos/chaos.sh
  Verify everything:  ./scripts/verify.sh
EOF
