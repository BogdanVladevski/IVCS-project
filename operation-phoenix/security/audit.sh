#!/usr/bin/env bash
# Operation Phoenix - security audit (Week 11).
#   1. Docker Bench for Security: CIS Docker Benchmark checks on the host + containers
#   2. Trivy: known CVEs in our three custom images
#   3. Quick runtime checks of our own hardening choices
# Results are written to security/results/.
set -uo pipefail
cd "$(dirname "$0")" || exit 1
mkdir -p results
STAMP=$(date +%Y%m%d-%H%M)

echo "== 1. Docker Bench for Security (CIS benchmark)"
docker run --rm --net host --pid host --userns host --cap-add audit_control \
  -e DOCKER_CONTENT_TRUST="${DOCKER_CONTENT_TRUST:-}" \
  -v /etc:/etc:ro -v /usr/bin/containerd:/usr/bin/containerd:ro -v /usr/bin/runc:/usr/bin/runc:ro \
  -v /usr/lib/systemd:/usr/lib/systemd:ro -v /var/lib:/var/lib:ro \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  --label docker_bench_security \
  docker/docker-bench-security 2>&1 | tee "results/docker-bench-$STAMP.txt"
echo "   summary: $(grep -cE '^\[WARN\]' "results/docker-bench-$STAMP.txt") WARN, $(grep -cE '^\[PASS\]' "results/docker-bench-$STAMP.txt") PASS"

echo "== 2. Trivy image scan (HIGH/CRITICAL)"
for img in phoenix/api:1.0.0 phoenix/web:1.0.0 phoenix/responder:1.0.0; do
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock aquasec/trivy:latest \
    image --severity HIGH,CRITICAL --ignore-unfixed --no-progress "$img" \
    | tee "results/trivy-${img//[\/:]/_}-$STAMP.txt"
done

echo "== 3. Hardening self-check"
for c in phoenix-web phoenix-api phoenix-cache phoenix-responder; do
  docker inspect -f '{{.Name}}  user={{.Config.User}}  readonly={{.HostConfig.ReadonlyRootfs}}  capdrop={{.HostConfig.CapDrop}}  secopt={{.HostConfig.SecurityOpt}}  mem={{.HostConfig.Memory}}' "$c"
done | tee "results/hardening-$STAMP.txt"
echo "   responder has no direct docker.sock mount: $(docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' phoenix-responder | grep -q docker.sock && echo NO || echo yes)"
