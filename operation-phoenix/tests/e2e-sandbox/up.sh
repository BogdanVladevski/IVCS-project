#!/usr/bin/env bash
# Bring up the e2e stack on the local Docker engine (mirrors docker-compose.yml topology).
set -euo pipefail
cd "$(dirname "$0")"
docker rm -f phoenix-web phoenix-api phoenix-db phoenix-responder >/dev/null 2>&1 || true
docker network rm phoenix-frontend phoenix-backend >/dev/null 2>&1 || true
docker network create phoenix-frontend >/dev/null
docker network create --internal phoenix-backend >/dev/null
cp baseline/web/default.conf runtime/web/default.conf
rm -f reports/*

docker run -d --name phoenix-db --network phoenix-backend --network-alias db \
  --restart unless-stopped --memory 64m phoenix-test/db >/dev/null
docker run -d --name phoenix-api --network phoenix-frontend --network-alias api \
  --memory 128m --memory-swap 128m --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges:true \
  -e CHAOS_ENABLED=true -e CHAOS_TOKEN=test-token -e APP_VERSION=1.0.0 phoenix-test/api >/dev/null
docker network connect --alias api phoenix-backend phoenix-api
docker run -d --name phoenix-web --network phoenix-frontend --network-alias web \
  -v "$PWD/runtime/web:/etc/nginx/conf.d:ro" --memory 64m phoenix-test/web >/dev/null
docker run -d --name phoenix-responder --network phoenix-frontend -p 9095:9095 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD/reports:/reports" -v "$PWD/runtime/web:/phoenix/managed/web" \
  -v "$PWD/baseline/web:/phoenix/baseline/web:ro" \
  -v "$PWD/phoenix-test.yml:/etc/phoenix/phoenix.yml:ro" \
  -e PHOENIX_CONFIG=/etc/phoenix/phoenix.yml phoenix-test/responder >/dev/null
docker network connect phoenix-backend phoenix-responder
echo "stack up"; sleep 6
docker ps --format 'table {{.Names}}\t{{.Status}}'
