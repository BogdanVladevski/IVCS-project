#!/usr/bin/env bash
# Operation Phoenix - first start (inside the VM).
# Creates .env with random secrets, prepares runtime config, builds and starts the stack.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  rnd() { head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 20; }
  sed -e "s/change-me-db/$(rnd)/" -e "s/change-me-grafana/$(rnd)/" -e "s/change-me-chaos/$(rnd)/" \
      .env.example > .env
  chmod 600 .env
  echo ">> Created .env with random passwords"
fi

# Running copy of the web config (the responder restores it from app/web/default.conf on drift)
mkdir -p runtime/web reports
[ -f runtime/web/default.conf ] || cp app/web/default.conf runtime/web/default.conf
# responder runs as uid 10002 (group 101 = nginx): it must write the config and reports
sudo chown -R 10002:101 runtime/web reports
sudo chmod 0775 runtime/web reports
sudo chmod 0644 runtime/web/default.conf

docker compose up -d --build
echo ">> Waiting for all services to become healthy..."
for _ in $(seq 1 60); do
  unhealthy=$(docker compose ps --format '{{.Name}} {{.Health}}' | awk '$2!="" && $2!="healthy"' | wc -l)
  [ "$unhealthy" -eq 0 ] && break
  sleep 3
done
docker compose ps

IP=$(hostname -I | awk '{print $1}')
GPASS=$(grep GRAFANA_ADMIN_PASSWORD .env | cut -d= -f2)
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
