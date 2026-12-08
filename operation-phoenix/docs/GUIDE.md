# Operation Phoenix: team guide

Plain-English guide for the five of us: where everything is, how to run it, and
what to do when it breaks. The measured numbers are in [RESULTS.md](RESULTS.md),
and every bug we found and fixed is in [../AUDIT.md](../AUDIT.md).

## 1. Repo map

Owners: **Bogdan** = responder + architecture · **Mila** = `vm/` ·
**Viktor** = `app/`, `db/`, compose · **Boris** = `monitoring/`, `chaos/`, `tests/` ·
**Jana** = `k8s/`, `security/`

| Path | What it is | Owner |
|---|---|---|
| `README.md` | Project overview, architecture, quick start, results table | Bogdan |
| `DEMO.md` | 12-minute live demo script + likely questions | Bogdan |
| `AUDIT.md` | Audit findings, severity, fix and status for each | Bogdan |
| `docs/GUIDE.md` | This file | Bogdan |
| `docs/RESULTS.md` | Measured MTTD/MTTR per chaos scenario + security audit summary | Boris |
| `.env.example` | Template for `.env` (passwords, chaos token, `PHOENIX_BIND`). `.env` itself is git-ignored | Viktor |
| `.gitignore`, `.gitattributes` | What git ignores; forces LF line endings (Windows-safe shell scripts) | Bogdan |
| `docker-compose.yml` | The whole stack: 12 services, 4 networks, 3 volumes, hardening | Viktor |
| `docker-compose.desktop.yml` | Override for Docker Desktop (Windows/macOS): node-exporter mount fix | Viktor |
| `app/api/app.py` | Phoenix Shop API (Flask + Waitress): health, ready, metrics, products, orders, chaos endpoints | Viktor |
| `app/api/Dockerfile`, `requirements.txt` | Multi-stage, non-root (uid 10001) API image | Viktor |
| `app/api/tests/test_app.py` | API input-validation tests | Viktor |
| `app/web/default.conf` | **Known-good** NGINX config (the responder's baseline) | Viktor |
| `app/web/index.html` | The shop page | Viktor |
| `app/web/Dockerfile` | Unprivileged NGINX 1.30 image (uid 101), security-patched at build | Viktor |
| `db/init.sql` | Tables + seed data: the IT services catalogue | Viktor |
| `responder/phoenix.yml` | Responder config: services, probes, timings, ladder limits | Bogdan |
| `responder/phoenix/engine.py` | The closed loop: watchdog, incidents, recover, verify, escalate | Bogdan |
| `responder/phoenix/diagnose.py` | Root-cause rules (missing → paused → OOM → drift → ... → transient → unresponsive) | Bogdan |
| `responder/phoenix/playbooks.py` | Escalation ladder: which fix to try for each cause | Bogdan |
| `responder/phoenix/docker_ops.py` | Every Docker action the responder may take (via the socket proxy) | Bogdan |
| `responder/phoenix/probes.py` | HTTP/TCP health probes | Bogdan |
| `responder/phoenix/report.py` | Writes `reports/INC-*.md` and `.json` | Bogdan |
| `responder/phoenix/server.py` | HTTP API on :9095 (`/alerts`, `/incidents`, `/metrics`, `/health`) | Bogdan |
| `responder/phoenix/config.py`, `models.py` | Config loader; data types (Incident, Cause, ...) | Bogdan |
| `responder/tests/test_engine.py` | 36 unit tests with a fake Docker engine | Bogdan |
| `monitoring/prometheus/prometheus.yml` | Scrape targets (api, responder, cAdvisor, node, blackbox probes) | Boris |
| `monitoring/prometheus/alert.rules.yml` | Alert rules; `action: auto-recover` alerts go to the responder | Boris |
| `monitoring/alertmanager/alertmanager.yml` | Routing to the responder webhook + inhibit rules | Boris |
| `monitoring/blackbox/blackbox.yml` | HTTP/TCP probe modules | Boris |
| `monitoring/grafana/` | Datasource + "Operation Phoenix" dashboard (provisioned automatically) | Boris |
| `chaos/chaos.sh` | 10 failure scenarios (`crash`, `db-stop`, `hang`, `oom`, `pause`, `netsplit`, `drift`, `bad-deploy`, `delete`, `cpu`) | Boris |
| `tests/e2e-sandbox/` | First end-to-end harness (stand-ins, faster config). Superseded numbers; kept as history | Boris |
| `k8s/*.yaml` | Namespace/config/secret, Postgres StatefulSet + Redis, API + web Deployments, HPA, PDB, NetworkPolicy | Jana |
| `k8s/phoenix-k8s.sh` | deploy / kill-pod / hang / oom / db-down / bad-release / scale / teardown | Jana |
| `security/audit.sh` | Docker Bench (CIS), Trivy CVE scan, hardening self-check → `security/results/` | Jana |
| `security/docker-bench.Dockerfile` | Docker Bench with a current Docker CLI (the official image is too old for Docker 29) | Jana |
| `vm/create-vm.sh` | Creates the VirtualBox VM (runs on the host: Linux, macOS, Windows Git Bash) | Mila |
| `vm/provision.sh` | Inside the VM: Docker, Compose, firewall, optional k3s | Mila |
| `vm/snapshot.sh` | Host: take / list / restore / clone / export the VM (Tier 3) | Mila |
| `scripts/init.sh` | First start: `.env` with random secrets, runtime config, build + start | Viktor |
| `scripts/verify.sh` | 18 checks across every layer; exit code 0 = all green | Boris |
| `runtime/web/default.conf` | **Running** NGINX config (git-ignored; created by init.sh; chaos target) | n/a |
| `reports/` | Generated incident reports (git-ignored, except `.gitkeep`) | n/a |

## 2. How to run it

You need Docker with Compose v2, `bash`, `curl` and `jq`.

### A. Ubuntu VM (the "real" setup, Linux path)

On the host (Mila's part). On Windows, run these in **Git Bash**:

```bash
cd operation-phoenix
VM_PASS='choose-a-password' ./vm/create-vm.sh "C:/path/to/ubuntu-24.04.x-live-server-amd64.iso"
#   optional: RAM_MB=4096 CPUS=4  (see the notes below)
# wait 10-15 min for the unattended install, then copy the project in
# (without the laptop's .env, runtime/ and reports/):
tar --exclude=./.env --exclude=./runtime --exclude=./reports --exclude=./security/results -cf - . \
  | ssh -p 2222 phoenix@127.0.0.1 'mkdir -p operation-phoenix/reports && tar -xf - -C operation-phoenix'
ssh -p 2222 phoenix@127.0.0.1
```

Inside the VM:

```bash
cd operation-phoenix
sudo ./vm/provision.sh            # or: sudo WITH_K3S=1 ./vm/provision.sh   (adds Kubernetes)
exit                              # log out and back in (docker group)
ssh -p 2222 phoenix@127.0.0.1
cd operation-phoenix && ./scripts/init.sh && ./scripts/verify.sh
```

Back on the host: `./vm/snapshot.sh take phoenix-baseline`.

Notes for Windows hosts:
- `VBoxManage` does not need to be on PATH; the scripts find `C:\Program Files\Oracle\VirtualBox`.
- With Hyper-V / WSL2 / Docker Desktop enabled, VirtualBox runs on top of Hyper-V (green
  turtle icon in the status bar). It works, but more slowly. Nested virtualisation is
  off by default (set `NESTED_VIRT=1` only on a host without Hyper-V).
- RAM: the VM takes 6 GB by default and Docker Desktop's WSL VM takes up to about 8 GB.
  On a 16 GB laptop, quit Docker Desktop while the VM runs, or use `RAM_MB=4096`.
- **Stop the laptop stack first** (`docker compose down`): the VM's NAT port forwards
  use the same host ports (8080, 3000, 9090, 9093, 9095).

### B. Laptop with Docker Desktop (Windows Git Bash or macOS)

```bash
cd operation-phoenix
./scripts/init.sh        # detects Docker Desktop: adds the override, binds admin ports to 127.0.0.1
./scripts/verify.sh      # expect "18 passed, 0 failed"
./chaos/chaos.sh crash   # or any other scenario; ./chaos/chaos.sh alone shows the menu
```

On Docker Desktop, `init.sh` writes `COMPOSE_FILE=docker-compose.yml:docker-compose.desktop.yml`
into `.env`, so plain `docker compose ps / logs / up -d` commands use the override too.

Known Docker Desktop limits (not bugs in our code):
- cAdvisor sees no per-container data, so the Grafana CPU and memory panels and the container memory alerts stay empty.
- The responder's disk check sees the Docker Desktop VM disk, not your laptop disk.

### C. Kubernetes

Use k3s in the VM (`WITH_K3S=1`), or Docker Desktop → Settings → Kubernetes → Enable. Then:

```bash
./k8s/phoenix-k8s.sh deploy      # builds images, loads them into the cluster, applies k8s/
./k8s/phoenix-k8s.sh kill-pod    # ReplicaSet replaces it
./k8s/phoenix-k8s.sh hang        # liveness probe restarts it
./k8s/phoenix-k8s.sh bad-release # rollout stalls, old pods keep serving, rollback
./k8s/phoenix-k8s.sh teardown
```

Shop on Kubernetes: `http://<VM-IP or localhost>:30080`. NetworkPolicy is only enforced
on k3s; Docker Desktop's Kubernetes ignores it.

## 3. URLs, ports and credentials

| URL | What | Login |
|---|---|---|
| http://localhost:8080 | Phoenix Shop (NGINX → API → Postgres/Redis) | none |
| http://localhost:3000 | Grafana, dashboard "Operation Phoenix" | `admin` / `GRAFANA_ADMIN_PASSWORD` from `.env` |
| http://localhost:9090 | Prometheus (targets, alerts) | none |
| http://localhost:9093 | Alertmanager | none |
| http://localhost:9095/incidents | Responder: active + recent incidents (JSON) | none |
| http://localhost:9095/incidents/INC-... | One incident report (Markdown) | none |
| http://localhost:30080 | Shop on Kubernetes (NodePort) | none |
| `ssh -p 2222 phoenix@127.0.0.1` | VM over the NAT port forward (or `192.168.56.x:22` host-only) | `VM_PASS` you chose |

- **Credentials** live only in `.env`, which `init.sh` creates with random values. Never commit it. To see the Grafana password: `grep GRAFANA .env`.
- **Not reachable from outside:** Postgres (5432) and Redis (6379) are on the internal `phoenix-backend` network.
- **Admin ports** (3000/9090/9093/9095) listen on `PHOENIX_BIND`: `0.0.0.0` in the VM, `127.0.0.1` on a laptop.

**Reset everything.** This is destructive: it deletes the database, Grafana and Prometheus data.

```bash
docker compose down -v                     # stop, remove containers, networks AND volumes
rm -rf runtime reports/*.md reports/*.json # VM: sudo rm -rf ... (files belong to uid 10002)
rm .env                                    # optional: new passwords on the next init.sh
./scripts/init.sh
```

A softer reset (keeps the data): `docker compose down && ./scripts/init.sh`.
To restore only the web config: `cp app/web/default.conf runtime/web/default.conf`.

## 4. How the closed loop works (10 lines)

1. **Detect:** every 5 s the watchdog probes each service (`engine.py` `tick()`, `probes.py`). After 2 failures in a row it opens an incident.
2. In parallel, Prometheus probes the services via blackbox; `ServiceProbeFailed` fires and Alertmanager POSTs it to `/alerts` (`alert.rules.yml`, `alertmanager.yml`, `server.py`).
3. Only one incident per service can be active, so whichever path is first wins and the other is logged as a duplicate (`engine.py` `open_incident()`).
4. **Diagnose:** `diagnose.py` checks, in order: missing, paused, OOM-killed, config drift (SHA-256 against the baseline), crash loop, exited, network detached, dependency down, healthy again (transient), unresponsive.
5. If a dependency is the real cause (db down → api failing), it fixes the dependency first and links the incidents (`engine.py` `_handle()`).
6. **Recover:** `playbooks.py` maps each cause to a ladder: least invasive fix first (start / unpause / reconnect / restore config), then recreate from the recorded spec.
7. Every action goes through `docker_ops.py`, which reaches Docker only through the filtering socket proxy.
8. **Verify:** 3 healthy probes in a row, 2 s apart, and Docker must not report the container unhealthy (`engine.py` `_verify()`). If verification fails, try the next rung.
9. **Escalate:** when the ladder is exhausted, the state becomes `escalated`, a webhook is sent if configured, and the note says to restore the VM snapshot (Tier 3, `vm/snapshot.sh restore`).
10. **Report:** `report.py` writes `reports/INC-*.md/.json` (timeline, evidence, MTTD, MTTR, downtime); Prometheus metrics feed the Grafana dashboard.

Latent faults (config drift, a missing network while still healthy) are found by the
watchdog *before* users notice (`source = watchdog:drift / watchdog:topology`).

## 5. Troubleshooting: the 5 most likely problems

| Symptom | Cause | Fix |
|---|---|---|
| `bash: ./scripts/init.sh: /usr/bin/env: bash\r` or `$'\r': command not found` | Scripts were checked out with Windows (CRLF) line endings | `.gitattributes` prevents this for fresh clones. In an old checkout: commit or stash your changes first, then `git rm --cached -r . && git reset --hard` (this discards uncommitted changes), or run `dos2unix` on the `*.sh` files |
| `docker compose up` fails with `path / is mounted on / but it is not a shared or slave mount` | Docker Desktop without the override | Run `./scripts/init.sh` (it adds `COMPOSE_FILE` to `.env`), or `docker compose -f docker-compose.yml -f docker-compose.desktop.yml up -d` |
| `verify.sh` / `chaos.sh` say `'jq' is required`, or jq is "not found" right after installing it | jq missing, or the terminal started before it was installed | `winget install jqlang.jq` / `sudo apt install jq`, then open a **new** terminal (VS Code: restart it) |
| Port already in use (8080/3000/9090/5432...), or verify fails on a port check | Another program on the laptop (a local PostgreSQL, another web server), or the VM's NAT forwards and the laptop stack running at the same time | Run only one of VM / laptop stack. `Get-NetTCPConnection -LocalPort 8080` (PowerShell) shows who holds a port |
| Responder shows `unhealthy`, or nothing gets fixed | Check `docker logs phoenix-responder`. `/health` returns 503 if the watchdog has stalled; `permission denied` on `/reports` means `init.sh` was not run (VM: wrong owner) | `docker compose restart responder`. VM: `sudo chown -R 10002:101 runtime/web reports` |

More checks:
- `docker compose ps`: everything Up/healthy?
- `curl localhost:9095/incidents | jq '.active'`: is something still being handled?
- Prometheus → Status → Targets: is every target up?

## 6. Pre-presentation checklist (from DEMO.md)

- [ ] Laptop stack stopped (`docker compose down`) if you present from the VM (ports collide)
- [ ] VM started: `VBoxManage startvm phoenix-vm --type headless` (Windows: `"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"`)
- [ ] `ssh -p 2222 phoenix@127.0.0.1`, `cd operation-phoenix`
- [ ] `./scripts/verify.sh` → **18 passed, 0 failed** (if not: `docker compose up -d` and re-check)
- [ ] Clear old reports: `sudo rm -f reports/*.md reports/*.json`
- [ ] Browser tabs: Shop `:8080`, Grafana `:3000` (dashboard *Operation Phoenix*, refresh 5 s, last 15 min), Alertmanager `:9093`, Responder `:9095/incidents`
- [ ] Terminals: left = commands, right = `docker logs -f phoenix-responder`
- [ ] `./vm/snapshot.sh list` shows `phoenix-baseline`
- [ ] `security/results/hardening-*.txt` exists (run `./security/audit.sh` once beforehand)
- [ ] If showing Kubernetes: `./k8s/phoenix-k8s.sh status` shows all pods Running
- [ ] Fallback ready: laptop stack (section 2B), screen recording, docs/RESULTS.md
- [ ] Numbers on the slides = docs/RESULTS.md (detect ≈ 8 s, recover ≈ 6.5 s median)
