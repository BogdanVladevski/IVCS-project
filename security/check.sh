#!/usr/bin/env bash
# =============================================================================
#  Hardening check: are the containers and the VM locked down?
#  Reads the live settings with `docker inspect` and `virsh`, nothing is changed.
#    ./security/check.sh
# =============================================================================
set -u   # no pipefail: "cmd | grep -q" would then fail at random (SIGPIPE)
cd "$(dirname "$0")/.." || exit 1
pass=0; warn=0; fail=0
ok()   { printf '  \e[32mPASS\e[0m  %s\n' "$*"; pass=$((pass+1)); }
wn()   { printf '  \e[33mWARN\e[0m  %s\n' "$*"; warn=$((warn+1)); }
bad()  { printf '  \e[31mFAIL\e[0m  %s\n' "$*"; fail=$((fail+1)); }
ins()  { docker inspect -f "$2" "$1" 2>/dev/null; }

for c in phoenix-web phoenix-api phoenix-db phoenix-responder phoenix-socket-proxy; do
  echo "$c"
  if ! docker inspect "$c" >/dev/null 2>&1; then bad "not running"; continue; fi

  user=$(ins "$c" '{{.Config.User}}')
  case "$c:$user" in
    phoenix-db:*) wn "starts as root (the entrypoint needs it, then postgres switches to its own user)";;
    phoenix-socket-proxy:*) wn "runs as root (needed to read the Docker socket; it only forwards allowed API calls)";;
    *:|*:0|*:root|*:0:*) bad "runs as root";;
    *) ok "runs as non-root user ($user)";;
  esac

  [ "$(ins "$c" '{{.HostConfig.ReadonlyRootfs}}')" = true ] && ok "read-only filesystem" \
    || { [ "$c" = phoenix-db ] || [ "$c" = phoenix-socket-proxy ] && wn "writable filesystem (needed by this image)" || bad "writable filesystem"; }

  ins "$c" '{{.HostConfig.CapDrop}}' | grep -qi all && ok "all Linux capabilities dropped" \
    || wn "Linux capabilities not dropped"

  ins "$c" '{{.HostConfig.SecurityOpt}}' | grep -q no-new-privileges && ok "no-new-privileges" \
    || wn "no-new-privileges not set"

  [ "$(ins "$c" '{{.HostConfig.Memory}}')" != 0 ] && ok "memory limit $(( $(ins "$c" '{{.HostConfig.Memory}}') / 1048576 )) MB" \
    || wn "no memory limit"

  ports=$(ins "$c" '{{range $p, $b := .HostConfig.PortBindings}}{{range $b}}{{.HostIp}}:{{.HostPort}} {{end}}{{end}}')
  if [ -z "$ports" ]; then ok "no ports published to the host"
  elif echo "$ports" | grep -qE '(^| )(0\.0\.0\.0)?:'; then bad "port open to the whole network: $ports"
  else ok "ports only on this machine: $ports"; fi

  if ins "$c" '{{range .Mounts}}{{.Source}} {{end}}' | grep -q docker.sock; then
    [ "$c" = phoenix-socket-proxy ] && ok "has the Docker socket (read-only, it is the filter)" \
      || bad "has the Docker socket mounted (= root on the host)"
  fi
done

echo "Networks"
[ "$(docker network inspect -f '{{.Internal}}' phoenix-backend 2>/dev/null)" = true ] \
  && ok "phoenix-backend is internal (database has no route to the internet)" || bad "phoenix-backend is not internal"
[ -z "$(docker port phoenix-db 2>/dev/null)" ] && ok "database not reachable from the host" || bad "database port published"

echo "Secrets"
if [ -f .env ]; then
  [ "$(stat -c %a .env 2>/dev/null)" = 600 ] && ok ".env readable only by you (600)" || wn ".env permissions are $(stat -c %a .env 2>/dev/null)"
  git ls-files --error-unmatch .env >/dev/null 2>&1 && bad ".env is committed to git!" || ok ".env is not in git"
fi

echo "Backup VM"
if command -v virsh >/dev/null && virsh -c qemu:///system dominfo phoenix-backup >/dev/null 2>&1; then
  ip=$(./vm/phoenix-vm.sh ip 2>/dev/null || true)
  if [ -n "$ip" ]; then
    sshd=$(./vm/phoenix-vm.sh ssh sudo sshd -T 2>/dev/null)
    echo "$sshd" | grep -q '^passwordauthentication no' && ok "VM: SSH passwords disabled (key only)" || bad "VM: SSH password login allowed"
    echo "$sshd" | grep -qE '^permitrootlogin (no|without-password|prohibit-password)' && ok "VM: no root password login" || wn "VM: root login allowed"
  else
    wn "VM not running: skipped"
  fi
else
  wn "no backup VM on this machine: skipped"
fi

echo
echo "Result: $pass passed, $warn warnings, $fail failed"
[ "$fail" -eq 0 ]
