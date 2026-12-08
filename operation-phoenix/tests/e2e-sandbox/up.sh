#!/usr/bin/env bash
# Bring up the e2e stack on the local Docker engine (mirrors docker-compose.yml topology).
# Uses the REAL api and responder code; web and db are small stand-ins (see README.md).
set -euo pipefail
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1                     # Git Bash: keep container paths as they are
HERE=$(pwd -W 2>/dev/null || pwd)             # Windows path for Docker Desktop, plain path elsewhere

# Same container names and port as the real stack: never run both at once.
if [ -n "$(docker ps -q --filter label=com.docker.compose.project=phoenix)" ]; then
  echo "The full stack (compose project 'phoenix') is running. Stop it first: docker compose down"
  exit 1
fi

echo ">> Building test images"
docker build -q -t phoenix-test/api ../../app/api >/dev/null
docker build -q -t phoenix-test/responder ../../responder >/dev/null
for s in db web; do
  docker build -q -t "phoenix-test/$s" -f - standins >/dev/null <<EOF
FROM python:3.12-slim
COPY ${s}_standin.py /standin.py
CMD ["python", "-u", "/standin.py"]
EOF
done

mkdir -p baseline/web runtime/web reports
cp ../../app/web/default.conf baseline/web/default.conf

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
  -v "$HERE/runtime/web:/etc/nginx/conf.d:ro" --memory 64m phoenix-test/web >/dev/null
docker run -d --name phoenix-responder --network phoenix-frontend -p 9095:9095 \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$HERE/reports:/reports" -v "$HERE/runtime/web:/phoenix/managed/web" \
  -v "$HERE/baseline/web:/phoenix/baseline/web:ro" \
  -v "$HERE/phoenix-test.yml:/etc/phoenix/phoenix.yml:ro" \
  -e PHOENIX_CONFIG=/etc/phoenix/phoenix.yml phoenix-test/responder >/dev/null
docker network connect phoenix-backend phoenix-responder
echo "stack up"; sleep 6
docker ps --format 'table {{.Names}}\t{{.Status}}'
echo "Next: python scenarios.py   (cleanup: docker rm -f phoenix-web phoenix-api phoenix-db phoenix-responder; docker network rm phoenix-frontend phoenix-backend)"
