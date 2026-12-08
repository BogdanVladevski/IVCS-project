# Operation Phoenix

**Closed-loop incident response for a small-business IT environment**
CSCI 3711 Introduction to Virtualization and Container Systems · UACS · 2026/27

Operation Phoenix runs a small business's online shop on a virtualised Linux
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

```bash
# On the host (VirtualBox installed)
./vm/create-vm.sh ~/Downloads/ubuntu-24.04-live-server-amd64.iso
# Inside the VM
sudo ./vm/provision.sh          # Docker, Compose, firewall (WITH_K3S=1 adds Kubernetes)
./scripts/init.sh               # random secrets, build, start, print URLs
./scripts/verify.sh             # all layers green?
./chaos/chaos.sh                # break something and watch it heal
# Back on the host
./vm/snapshot.sh take phoenix-baseline
```

| URL (via NAT port forward) | |
|---|---|
| http://localhost:8080 | Phoenix Shop |
| http://localhost:3000 | Grafana dashboard "Operation Phoenix" |
| http://localhost:9090 | Prometheus |
| http://localhost:9093 | Alertmanager |
| http://localhost:9095/incidents | Responder: active + recent incidents |

## Failure scenarios (tested)

| # | Fault injected | Diagnosis | Automatic fix | Time to recover* |
|---|---|---|---|---|
| S1 | API killed (SIGKILL) | container_crashed | start | 3.2 s |
| S2 | DB container stopped | container_crashed/stopped | start | 3.2 s |
| S3 | API deadlock | unresponsive | restart (2 s grace) | 7.4 s |
| S4 | Memory leak → OOM | container_oom | raise limit ×1.5 + restart | 3.2 s |
| S5 | Web paused | container_paused | unpause | 2.1 s |
| S6 | API removed from backend network | network_detached | reconnect | 2.0 s (no outage) |
| S7 | Live config edited | config_drift | restore baseline + restart | 13.3 s (no outage) |
| S8 | Broken config deployed | config_drift | restore baseline + restart | 3.2 s |
| S9 | API container deleted | container_missing | recreate from baseline spec | 3.2 s |
| S10 | Alert from Alertmanager | container_crashed | start | 3.2 s |

\*Detection to verified healthy, measured end-to-end against a real Docker
Engine (see `tests/e2e-sandbox/`). Responder unit tests: `cd responder && pytest -q` (24 tests).

## Repository layout

```
app/            Phoenix Shop: api/ (Flask + chaos endpoints), web/ (NGINX + page)
db/             schema + seed data
responder/      Phoenix Responder (phoenix/*.py), config, Dockerfile, unit tests
monitoring/     Prometheus (scrape + alert rules), Alertmanager, blackbox, Grafana
chaos/          chaos.sh: 10 failure scenarios
k8s/            Kubernetes manifests + phoenix-k8s.sh (deploy, kill-pod, hang, oom, bad-release...)
vm/             create-vm.sh, provision.sh, snapshot.sh (take/restore/clone/export)
security/       audit.sh: Docker Bench for Security, Trivy, hardening self-check
scripts/        init.sh (first start), verify.sh (post-incident verification)
tests/          e2e-sandbox/: end-to-end harness, results, sample incident reports
reports/        generated post-incident reports (Markdown + JSON)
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
