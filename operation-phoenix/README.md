# Operation Phoenix

**Closed-loop incident response for a small-business IT environment**
CSCI 3711 Introduction to Virtualization and Container Systems · UACS · 2026/27

Operation Phoenix runs the online shop of a small managed-IT-services company
(backups, endpoint protection, help desk, cloud hosting) on a virtualised Linux
server and makes it heal itself. When something breaks, the system detects it,
works out the root cause, applies the right fix, checks that the fix worked
and writes a post-incident report, with no human involved.

```
 detect ──► diagnose ──► recover ──► verify ──► report
   ▲                                    │ fail
   └──────── escalation ladder ◄────────┘ (next rung → human + VM snapshot)
```

## Architecture

| Layer | Technology | Course weeks |
|---|---|---|
| Hypervisor | VirtualBox (Type 2), Ubuntu Server 24.04 guest, NAT + host-only NICs, snapshots, clone, OVA export | 1–3, 9 |
| Containers | Docker Engine, multi-stage Dockerfiles, Compose, 4 segmented networks, named volumes | 4–5, 9 |
| Workload | Phoenix Shop: NGINX → Flask API → PostgreSQL + Redis | 5, 12 |
| Monitoring | Prometheus, blackbox exporter, cAdvisor, node-exporter, Alertmanager, Grafana | 10, 12 |
| Automation | **Phoenix Responder** (Python): watchdog + Alertmanager webhook → diagnosis → playbooks → verification → reports | n/a |
| Orchestration | Kubernetes (k3s): Deployments, StatefulSet + PVC, probes, rolling update/rollback, HPA, PDB, NetworkPolicy | 6–7 |
| Security | non-root, read-only rootfs, `cap_drop: ALL`, `no-new-privileges`, Docker socket proxy, internal networks, Docker Bench, Trivy | 8, 11 |

### Three tiers of recovery

| Tier | Mechanism | Handles |
|---|---|---|
| 0 | Docker restart policy + HEALTHCHECK / Kubernetes kubelet | simple process exits |
| 1–2 | **Phoenix Responder**: diagnosis + escalation ladder | crash, stop, OOM, hang, pause, network split, config drift, deleted container, dependency outage, disk pressure |
| 3 | VirtualBox snapshot restore (`vm/snapshot.sh restore`) | anything the ladder cannot fix |

## Quick start

Full step-by-step instructions, URLs, credentials, reset and troubleshooting:
**[docs/GUIDE.md](docs/GUIDE.md)**.

```bash
# A. The real setup: Ubuntu VM in VirtualBox
./vm/create-vm.sh /path/to/ubuntu-24.04-live-server-amd64.iso   # on the host (Windows: Git Bash)
sudo ./vm/provision.sh          # inside the VM: Docker, Compose, firewall (WITH_K3S=1 adds Kubernetes)
./scripts/init.sh               # random secrets, build, start, print URLs
./scripts/verify.sh             # 18 checks across every layer
./chaos/chaos.sh                # break something and watch it heal
./vm/snapshot.sh take phoenix-baseline                           # back on the host

# B. A laptop with Docker Desktop (Windows Git Bash / macOS): same commands, no VM
./scripts/init.sh && ./scripts/verify.sh && ./chaos/chaos.sh crash
```

Needs Docker with Compose v2, `bash`, `curl` and `jq`. On Docker Desktop, `init.sh` adds
`docker-compose.desktop.yml` and binds the admin ports to `127.0.0.1` automatically.

| URL | |
|---|---|
| http://localhost:8080 | Phoenix Shop |
| http://localhost:3000 | Grafana dashboard "Operation Phoenix" (`admin` / password in `.env`) |
| http://localhost:9090 | Prometheus |
| http://localhost:9093 | Alertmanager |
| http://localhost:9095/incidents | Responder: active + recent incidents |

## Failure scenarios (measured)

Measured on 2026-12-08 with the real images and the shipped `responder/phoenix.yml`
(Docker Engine 29.10.1, Docker Desktop on Windows 11). One run per scenario; every
value comes from the responder's incident reports. Details and caveats:
[docs/RESULTS.md](docs/RESULTS.md).

| `chaos.sh` | Fault injected | Diagnosis | Automatic fix | Detect | Recover* |
|---|---|---|---|---|---|
| S1 `crash` | API killed (SIGKILL) | container_crashed | start | 8.3 s | 6.5 s |
| S2 `db-stop` | DB container stopped | container_stopped (+ API: dependency_down, correlated) | start db | alert † | 6.4 s |
| S3 `hang` | API deadlock | unresponsive | restart (2 s grace) | 8.1 s | 12.0 s |
| S4 `oom` | Memory leak → OOM kill | container_oom | raise limit ×1.5 (256 → 384 MiB) + restart | alert † | 6.5 s |
| S5 `pause` | Web container paused | container_paused | unpause | 8.1 s | 14.3 s ‡ |
| S6 `netsplit` | API removed from backend network | network_detached | reconnect | 8.1 s | 4.3 s |
| S7 `drift` | Live config edited by hand | config_drift (latent, no outage) | restore baseline + restart | 0.0 s | 7.0 s |
| S8 `bad-deploy` | Broken config deployed + restarted | config_drift | restore baseline + restart | 8.7 s | 6.5 s |
| S9 `delete` | API container deleted | container_missing | recreate from recorded spec | 8.2 s | 6.8 s |
| S10 `cpu` | CPU saturation 60 s | n/a (warning alert only, no action by design) | none | n/a | not measured |

**9/9 recovered automatically, verify.sh 18/18 after each one.** Median time to recover
is 6.5 s; detection by the watchdog takes about 8 s (2 probes, 5 s apart).

- \* Detection → verified healthy (3 good probes in a row).
- † Opened first by the Alertmanager path. Its MTTD is counted from the alert's `startsAt`, which comes after the rule's 10 s `for:`, so it is not comparable.
- ‡ Includes waiting for Docker's next healthcheck (every 10 s) to clear "unhealthy".

The earlier sandbox numbers in `tests/e2e-sandbox/` (2-3 s) used a faster test config and
stand-ins for NGINX and Postgres; they are superseded.

**Tests:**
- Responder: `cd responder && python -m pytest -q` (36 tests)
- API: `cd app/api && python -m pytest -q` (8 tests)
- Configuration: `promtool`, `amtool`, `kubeconform` and shellcheck all pass (see [AUDIT.md](AUDIT.md))

## Repository layout

```
app/            Phoenix Shop: api/ (Flask + chaos endpoints + tests), web/ (NGINX + page)
db/             schema + seed data
responder/      Phoenix Responder (phoenix/*.py), config, Dockerfile, unit tests
monitoring/     Prometheus (scrape + alert rules), Alertmanager, blackbox, Grafana
chaos/          chaos.sh: 10 failure scenarios
k8s/            Kubernetes manifests + phoenix-k8s.sh (deploy, kill-pod, hang, oom, bad-release...)
vm/             create-vm.sh, provision.sh, snapshot.sh (take/restore/clone/export)
security/       audit.sh: Docker Bench for Security, Trivy, hardening self-check
scripts/        init.sh (first start), verify.sh (post-incident verification)
tests/          e2e-sandbox/: first end-to-end harness (historical sandbox results)
reports/        generated post-incident reports (Markdown + JSON, git-ignored)
docs/           GUIDE.md (team guide), RESULTS.md (measured results)
docker-compose.yml          the stack;  docker-compose.desktop.yml  Docker Desktop override
AUDIT.md        audit findings and their status
DEMO.md         live demo script for the presentation
```

## Team

| Member | ID | Area |
|---|---|---|
| Bogdan Vladevski | 6134 | Lead, architecture, Phoenix Responder |
| Mila Stepanoska | 6109 | Virtualization: VirtualBox VM, networking, snapshots |
| Viktor Stojkovski | 6205 | Containers: images, Compose, Phoenix Shop |
| Boris Protikj | 6373 | Observability, chaos engineering, testing |
| Jana Spirovska | 6075 | Kubernetes, security |

## LLM tools disclosure

As the course AI policy requires: Claude (Anthropic) was used to help draft code,
configuration and documentation. All output was reviewed, tested (unit + end-to-end)
and changed by the team. See the project documentation, section "LLM Tools Disclosure".
