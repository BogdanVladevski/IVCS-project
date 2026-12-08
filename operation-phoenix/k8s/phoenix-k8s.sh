#!/usr/bin/env bash
# Operation Phoenix - Kubernetes part (k3s inside the same VM).
# Usage: ./k8s/phoenix-k8s.sh <command>
#   deploy        build images, import them into k3s, apply all manifests
#   status        pods, services, HPA
#   kill-pod      delete one API pod        -> ReplicaSet creates a replacement
#   hang          freeze one API pod         -> liveness probe fails -> kubelet restarts it
#   oom           memory leak in one API pod -> OOMKilled -> restarted
#   db-down       scale db to 0              -> API pods become NotReady (no traffic) -> scale back
#   bad-release   roll out a broken image    -> rollout stalls, old pods keep serving -> rollback
#   scale N       scale the API to N replicas
#   teardown      delete the namespace
set -euo pipefail
cd "$(dirname "$0")/.."
NS=phoenix
K="kubectl -n $NS"
TOKEN=$(kubectl -n $NS get secret phoenix-secrets -o jsonpath='{.data.CHAOS_TOKEN}' 2>/dev/null | base64 -d || echo change-me-chaos)

# Make locally built images visible to the cluster's container runtime.
load_images() {
  local ctx; ctx=$(kubectl config current-context 2>/dev/null || true)
  if command -v k3s >/dev/null 2>&1; then
    docker save "$@" | sudo k3s ctr images import -          # k3s (the VM setup)
  elif [[ $ctx == kind-* ]]; then
    kind load docker-image "$@" --name "${ctx#kind-}"
  elif [[ $ctx == minikube ]]; then
    for i in "$@"; do minikube image load "$i"; done
  elif [[ $ctx == docker-desktop ]]; then
    :                                                          # shares Docker's image store
  else
    echo "!! unknown cluster '$ctx': make sure it can pull $*"
  fi
}
one_api_pod() { $K get pods -l app=api -o jsonpath='{.items[0].metadata.name}'; }
chaos() { $K exec "$1" -- python -c "import urllib.request as u; print(u.urlopen(u.Request('http://127.0.0.1:8000/chaos/$2', method='POST', headers={'X-Chaos-Token':'$TOKEN'}), timeout=3).read().decode())"; }

case "${1:-}" in
  deploy)
    docker build -t phoenix/api:1.0.0 app/api
    docker build -t phoenix/web:1.0.0 app/web
    load_images phoenix/api:1.0.0 phoenix/web:1.0.0
    kubectl apply -f k8s/00-namespace-config.yaml -f k8s/10-data.yaml -f k8s/20-app.yaml -f k8s/30-resilience.yaml
    $K rollout status deploy/api --timeout=180s
    $K rollout status deploy/web --timeout=120s
    IP=$(hostname -I 2>/dev/null | awk '{print $1}') || true
    echo "Shop: http://${IP:-localhost}:30080"
    ;;
  status)
    $K get pods -o wide; $K get svc; $K get hpa,pdb 2>/dev/null || true ;;
  kill-pod)
    P=$(one_api_pod); echo "Deleting $P"; $K delete pod "$P" --wait=false
    $K get pods -l app=api -w --request-timeout=40s || true ;;
  hang)
    P=$(one_api_pod); chaos "$P" hang
    echo "Watching restarts of $P (liveness: 3 x 5s)"; $K get pod "$P" -w --request-timeout=60s || true ;;
  oom)
    P=$(one_api_pod); chaos "$P" leak
    sleep 15; $K get pod "$P" -o jsonpath='{.status.containerStatuses[0].lastState.terminated.reason}{"\n"}' ;;
  db-down)
    $K scale statefulset/db --replicas=0
    echo "API pods lose readiness (traffic stops, no crash loop):"; sleep 15; $K get pods -l app=api
    $K scale statefulset/db --replicas=1; $K rollout status statefulset/db
    sleep 10; $K get pods -l app=api ;;
  bad-release)
    $K set image deploy/api api=phoenix/api:9.9.9-does-not-exist
    $K annotate deploy/api kubernetes.io/change-cause="v9.9.9 broken release" --overwrite
    sleep 20; $K get pods -l app=api
    echo "Old ReplicaSet still serves traffic (maxUnavailable=0). Rolling back:"
    $K rollout undo deploy/api; $K rollout status deploy/api; $K rollout history deploy/api ;;
  scale)
    $K scale deploy/api --replicas="${2:?replicas}"; $K get pods -l app=api ;;
  teardown)
    kubectl delete namespace $NS ;;
  *)
    sed -n '2,15p' "$0"; exit 1 ;;
esac
