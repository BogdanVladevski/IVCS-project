# Operation Phoenix: measured results (local run)

These numbers come from a real run of the full stack with the real images: NGINX,
Flask API, PostgreSQL 16, Redis 7, Prometheus, Alertmanager and the Phoenix Responder.
They replace the sandbox numbers in `tests/e2e-sandbox/` (stand-ins for NGINX and
Postgres, and a faster test config). Every value below is copied from the responder's
own `/incidents` data and `reports/INC-*.json`; nothing was edited or rounded by hand.

## Test environment

| | |
|---|---|
| Date | 2026-12-08 |
| Host | Windows 11 Pro, 16 GB RAM, 12 CPUs |
| Docker | Docker Desktop, Engine 29.10.1 (WSL2), Compose v5.8.1 |
| Compose files | `docker-compose.yml` + `docker-compose.desktop.yml` (set by `scripts/init.sh`) |
| Responder config | `responder/phoenix.yml` as shipped: watchdog every **5 s**, **2** failed probes to open an incident, **3** healthy probes 2 s apart to call it recovered |
| Images | `phoenix/web` on `nginx-unprivileged:1.30-alpine`, `phoenix/api` and `phoenix/responder` on `python:3.12-slim`, after all fixes in AUDIT.md |
| Not tested here | the Ubuntu VirtualBox VM (Tier 3) and Kubernetes; see the end of this file |

## Start-up and verification

| Step | Result |
|---|---|
| `./scripts/init.sh` | all 12 containers started; every container with a healthcheck reached `healthy` |
| `./scripts/verify.sh` before the chaos runs | **18 passed, 0 failed** |
| `./scripts/verify.sh` after **each** of the 9 scenarios | **18 passed, 0 failed** every time |

## Chaos scenarios

Each scenario was run once with `./chaos/chaos.sh <name>`. After each one the runner
waited 45 s for late alerts, saved every new incident from `GET :9095/incidents`,
checked that `reports/<id>.md` and `.json` existed, and ran `verify.sh`.

- **MTTD**: first failing signal → incident opened.
- **MTTR**: incident opened → verified healthy (3 good probes in a row).
- **Downtime**: first failing signal → verified healthy.

All values are in seconds.

| Scenario | Incident | Service | Detected by | Root cause | Action | MTTD | MTTR | Downtime | Outcome |
|---|---|---|---|---|---|---|---|---|---|
| S1 `crash` | `INC-20261208-151207-api` | api | watchdog | container_crashed | `api:start` | 8.25 | 6.52 | 14.77 | RESOLVED |
| S2 `db-stop` | `INC-20261208-151328-db` | db | alertmanager:ServiceProbeFailed | container_stopped | `db:start` | 0.0 † | 6.42 | 6.42 † | RESOLVED |
| S2 `db-stop` | `INC-20261208-151328-api` | api | watchdog | dependency_down | none (waited for the correlated db incident) | 11.2 | 7.19 | 18.39 | RESOLVED |
| S3 `hang` | `INC-20261208-151451-api` | api | watchdog | unresponsive | `api:restart` | 8.11 | 11.99 | 20.1 | RESOLVED |
| S4 `oom` | `INC-20261208-151613-api` | api | alertmanager:ServiceProbeFailed | container_oom | `api:raise_memory_and_restart` (256 → 384 MiB) | 0.0 † | 6.49 | 6.49 † | RESOLVED |
| S5 `pause` | `INC-20261208-151733-web` | web | watchdog | container_paused | `web:unpause` | 8.11 | 14.31 ‡ | 22.43 | RESOLVED |
| S6 `netsplit` | `INC-20261208-151901-api` | api | watchdog | network_detached | `api:reconnect_networks` | 8.11 | 4.27 | 12.38 | RESOLVED |
| S7 `drift` | `INC-20261208-152003-web` | web | watchdog:drift | config_drift | `web:restore_config_and_restart` | 0.0 | 7.0 | 0.0 § | RESOLVED |
| S8 `bad-deploy` | `INC-20261208-152121-web` | web | watchdog | config_drift | `web:restore_config_and_restart` | 8.68 | 6.53 | 15.21 | RESOLVED |
| S9 `delete` | `INC-20261208-152240-api` | api | watchdog | container_missing | `api:recreate` | 8.22 | 6.8 | 15.02 | RESOLVED |

**Summary**
- **9/9 scenarios** recovered automatically, with the correct root cause and no human action.
- **11 reports** were written (S1 was also run once before the recorder; that report is `INC-20261208-151130-api`).
- **Time to recover**, primary incident per scenario: median **6.5 s**, range 4.3-14.3 s.
- **Time to detect**, by the watchdog, excluding latent and alert-opened incidents: median **8.2 s**, range 8.1-11.2 s. That matches the config: 2 failed probes, 5 s apart, plus a 3 s probe timeout.
- **No double actions.** In S1, S3, S6 and S9 Alertmanager reported the same fault while the watchdog was already handling it, and in S4 the watchdog reported it while the Alertmanager incident was in progress. Every one of these was logged as `duplicate signal ... (already handling)` and caused no second action. No `transient` incidents appeared (finding N2 in AUDIT.md).

**How to read the marked values**
- **†** For incidents opened by Alertmanager, MTTD and downtime start at the alert's `startsAt`. Prometheus sets that only after `ServiceProbeFailed` has been failing for its `for: 10s`, so the real failure began earlier. These two values understate the outage; S1 and S3 show the real end-to-end figures for the same kind of fault.
- **‡** The web server answered HTTP 200 as soon as it was unpaused. Verification also waits until Docker's own healthcheck, which runs every 10 s, stops reporting `unhealthy`. That is a deliberate, conservative choice, and it is the extra ~10 s.
- **§** A latent fault: the broken config was restored before NGINX loaded it, so users saw no failure. The restore includes one controlled restart of web (well under a second).

**S9 check of the re-created container.** It kept user 10001, the read-only rootfs, `cap_drop: ALL`, `no-new-privileges`, both networks with the `api` alias, the raised 384 MiB limit and its Compose labels. The shop kept working through NGINX afterwards.

### Comparison with the sandbox numbers

The sandbox README showed recovery times of 2-3 s, because it used `phoenix-test.yml`
(watchdog every 2 s, verify every 1 s) and Python stand-ins instead of NGINX and
Postgres. With the shipped configuration and real images, recovery takes about 6-7 s
in most scenarios and detection about 8 s. The DEMO line "detected in 2 s" was
changed to match.

## Problems found during this run (all fixed, see AUDIT.md N1-N5)

- **N1:** after `docker compose restart` the watchdog thread died silently, because the socket proxy was not ready. Fixed and re-tested.
- **N2:** a service that was already healthy again got restarted. Fixed (the `transient` diagnosis).
- **N3:** a false incident at startup, while web was still booting. Fixed (120 s startup grace). The report of that false incident is kept as evidence in `reports/pre-fix/`.
- **N4:** the web image had 81 fixable HIGH/CRITICAL CVEs (Trivy). After upgrading the base image and applying `apk upgrade` there are 6, all in nginx 1.30.6, fixed upstream in 1.30.7 but not yet published as an unprivileged image.
- **verify.sh:** "db NOT reachable from the host" failed on this laptop because a separate PostgreSQL installed on Windows listens on 5432. The check now tests the container itself (no published ports, internal network).

## Security audit (`./security/audit.sh`, Docker Desktop)

Full output is in `security/results/` (kept out of git).

**Docker Bench for Security v1.6.1** (CIS Docker Benchmark), run with a current Docker CLI:

```
summary: 32 WARN, 29 PASS, 53 INFO checks
note: on Docker 29 Docker Bench v1.6.1 cannot parse 'docker images' (section 6 prints 'no such object')
```

How to read the 32 WARN checks:
- **Host and daemon (sections 1-3), 15 WARN.** These are about the Docker Desktop VM: audit rules, user namespaces, a separate partition. On the Ubuntu VM, `vm/provision.sh` sets `no-new-privileges`, `live-restore` and `userland-proxy: false` in `daemon.json`, which addresses 2.14, 2.15 and 2.16.
- **Images and containers (sections 4-5), 17 WARN.** Each one is either a design choice or comes from a third-party container:
  - 5.5 privileged: `phoenix-cadvisor` (needs cgroup and device access).
  - 5.6 sensitive dir `/` mounted: `phoenix-responder`, the read-only `/:/hostfs` used for the disk-pressure check (AUDIT L9, accepted).
  - 5.7 "sshd running": `phoenix-node-exporter`. This is a false positive: node-exporter shares the host PID namespace (5.16), so `ps` inside it sees the Docker Desktop VM's own sshd.
  - 5.32 docker socket: `phoenix-socket-proxy`, the one container that is meant to hold it.
  - 5.11 no memory limit and 5.13 writable rootfs: Prometheus, Alertmanager, blackbox, Grafana (and `phoenix-db` for 5.13). Possible future hardening.

  Our own four containers (web, api, cache, responder) pass the hardening self-check below.

**Trivy 0.68.1** (fixable HIGH/CRITICAL only):

| Image | Before fixes | After fixes |
|---|---|---|
| phoenix/web:1.0.0 | 81 (78 HIGH, 3 CRITICAL) | **6** (2 HIGH, 4 CRITICAL, all in nginx 1.30.6 → fixed in 1.30.7) |
| phoenix/api:1.0.0 | 7 HIGH | 7 HIGH (Debian packages in `python:3.12-slim`) |
| phoenix/responder:1.0.0 | 7 HIGH | 7 HIGH (same base) |

**Hardening self-check:**

```
/phoenix-web        user=101         readonly=true  capdrop=[ALL]  secopt=[no-new-privileges:true]  mem=134217728
/phoenix-api        user=10001       readonly=true  capdrop=[ALL]  secopt=[no-new-privileges:true]  mem=402653184
/phoenix-cache      user=999:1000    readonly=true  capdrop=[ALL]  secopt=[no-new-privileges:true]  mem=100663296
/phoenix-responder  user=10002:101   readonly=true  capdrop=[ALL]  secopt=[no-new-privileges:true]  mem=134217728
responder has no direct docker.sock mount: yes
```

(The api limit shows 384 MiB because the S4 OOM playbook raised it from 256 MiB.)

## Not run on this machine

- **Kubernetes (k3s):** no k3s, kind or minikube is installed, and Docker Desktop's
  Kubernetes is switched off. The kill-pod, hang and bad-release scenarios were **not run**.
  The manifests pass `kubeconform -strict` (16/16). To run them: enable Kubernetes in
  Docker Desktop (or use k3s in the VM), then `./k8s/phoenix-k8s.sh deploy`, `kill-pod`,
  `hang`, `bad-release`.
- **VirtualBox VM / Tier 3 snapshot restore:** not created (on purpose); see docs/GUIDE.md
  for the exact commands.
- **cAdvisor per-container metrics:** not available on Docker Desktop (it sees only the
  top-level `/docker` cgroup), so the Grafana container CPU and memory panels and the
  `ContainerOOMKilled` alert were empty in this run. OOM was still detected, by the watchdog
  and the `ServiceProbeFailed` alert.
- **S10 `cpu`** (alert only, no automatic action): not run.
