#!/usr/bin/env bash
# Operation Phoenix - security audit (Week 11).
#   1. Docker Bench for Security: CIS Docker Benchmark checks on the host + containers
#   2. Trivy: known CVEs in our three custom images
#   3. Quick runtime checks of our own hardening choices
# Results are written to security/results/ (git-ignored).
set -uo pipefail
cd "$(dirname "$0")" || exit 1
# Git Bash on Windows would rewrite "-v /etc:/etc" into Windows paths.
export MSYS_NO_PATHCONV=1
mkdir -p results
STAMP=$(date +%Y%m%d-%H%M)
BENCH_IMAGE=phoenix/docker-bench:v1.6.1
TRIVY_IMAGE=aquasec/trivy:0.68.1

echo "== 1. Docker Bench for Security (CIS benchmark)"
# Built locally from security/docker-bench.Dockerfile: the official image's
# Docker 18.06 client is rejected by Docker Engine 29+ (API too old).
docker build -q -t "$BENCH_IMAGE" -f docker-bench.Dockerfile . >/dev/null
docker run --rm --net host --pid host --userns host --cap-add audit_control \
  -e DOCKER_CONTENT_TRUST="${DOCKER_CONTENT_TRUST:-}" \
  -v /etc:/etc:ro -v /usr/bin/containerd:/usr/bin/containerd:ro -v /usr/bin/runc:/usr/bin/runc:ro \
  -v /usr/lib/systemd:/usr/lib/systemd:ro -v /var/lib:/var/lib:ro \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  --label docker_bench_security \
  "$BENCH_IMAGE" -b -l /tmp/docker-bench.log 2>&1 | tee "results/docker-bench-$STAMP.txt"
# Count numbered checks ("[WARN] 5.10 - ..."), not the per-container detail lines under them.
count() { grep -cE "^\[$1\] [0-9]" "results/docker-bench-$STAMP.txt"; }
echo "   summary: $(count WARN) WARN, $(count PASS) PASS, $(count INFO) INFO checks"
echo "   note: on Docker 29 Docker Bench v1.6.1 cannot parse 'docker images' (section 6 prints 'no such object')"

echo "== 2. Trivy image scan (HIGH/CRITICAL)"
for img in phoenix/api:1.0.0 phoenix/web:1.0.0 phoenix/responder:1.0.0; do
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock "$TRIVY_IMAGE" \
    image --severity HIGH,CRITICAL --ignore-unfixed --no-progress "$img" \
    | tee "results/trivy-${img//[\/:]/_}-$STAMP.txt"
done

echo "== 3. Hardening self-check"
for c in phoenix-web phoenix-api phoenix-cache phoenix-responder; do
  docker inspect -f '{{.Name}}  user={{.Config.User}}  readonly={{.HostConfig.ReadonlyRootfs}}  capdrop={{.HostConfig.CapDrop}}  secopt={{.HostConfig.SecurityOpt}}  mem={{.HostConfig.Memory}}' "$c"
done | tee "results/hardening-$STAMP.txt"
mounts=$(docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' phoenix-responder)
if grep -q docker.sock <<<"$mounts"; then sock=NO; else sock=yes; fi
echo "   responder has no direct docker.sock mount: $sock" | tee -a "results/hardening-$STAMP.txt"
