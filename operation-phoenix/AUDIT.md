# Operation Phoenix: audit report

Date: 2026-12-08 · Phase 1 audit, Status column added after Phase 2 fixes

> **Version 2 (redesign, same day).** After the audit the team decided the
> project was too big to run and present (12 containers, Kubernetes manifests,
> Prometheus/Grafana/Alertmanager, VirtualBox scripts, a separate test sandbox).
> Version 2 keeps the tested responder core and every fix below, and changes:
>
> | Removed | Replaced by |
> |---|---|
> | Redis cache | nothing (the API reads the database directly) |
> | Prometheus, Alertmanager, Grafana, blackbox, cAdvisor, node-exporter | the **Control Room** page in the responder (`docker stats` / `virsh domstats`) |
> | `k8s/`, `vm/` VirtualBox scripts, `chaos/chaos.sh`, `tests/e2e-sandbox/`, Docker Bench / Trivy scripts | Control Room buttons, `vm/phoenix-vm.sh` (**KVM/libvirt**), `backup/`, `security/check.sh` |
> | `scripts/init.sh`, `docker-compose.desktop.yml` | `./phoenix.sh` |
>
> New in v2: the responder also heals a **KVM virtual machine** (`vm_ops.py`),
> backups go to that VM with a systemd timer, and a disaster-recovery drill
> proves restores work. Findings that refer to removed files below are kept as
> history. Two new findings from measuring v2:
>
> | # | Finding | Status |
> |---|---|---|
> | N9 | After an escalation the watchdog re-opened the same incident on every check (seen with a 97 % full disk: one incident every 2 s) | fixed: 5-minute quiet period, test `test_escalated_service_is_not_reopened_every_tick` |
> | N10 | The disk playbook prunes dangling images and build cache on whatever machine it runs on; on a developer PC that is the developer's Docker | documented; level adjustable with `PHOENIX_DISK_THRESHOLD` |

## Environment audited

| Item | Found |
|---|---|
| OS | Windows 11 Pro (build 26300), Git Bash (MINGW64) + PowerShell |
| Docker | Docker Desktop, Engine 29.10.1 (WSL2 backend, cgroup v2, `cgroupfs` driver), Compose v5.8.1 |
| VirtualBox | 7.2.6, installed but **not on PATH** (`C:\Program Files\Oracle\VirtualBox`); Hyper-V / VBS is running |
| Kubernetes | `kubectl` 1.36.1; context `docker-desktop` exists but the cluster is **not running**; no k3s / kind / minikube |
| Python | 3.12.2 (`python`); `python3` is only the Microsoft Store stub; pytest not installed globally |
| git / gh | git 2.55 (`core.autocrlf=true`); `gh` not on PATH in Git Bash |
| Missing tools | `jq`, `shellcheck`, `trivy` (shellcheck/promtool/amtool/kubeconform were run through Docker) |
| Host RAM | 16 GB (Docker Desktop's WSL VM already takes about 7.7 GB) |

## Checks run

| Check | Result |
|---|---|
| `pytest -q` (responder, clean venv) | **22 passed, 2 failed**: `os.statvfs` does not exist on Windows (finding H5) |
| `docker compose --env-file .env.example config -q` | OK |
| YAML parse of all 13 `*.yml`/`*.yaml`, JSON parse of the dashboard | OK |
| `bash -n` on all 9 `*.sh` | OK |
| shellcheck (koalaman/shellcheck:stable) | 2 warnings (SC2337), 1 info (SC1091) (finding L10) |
| `promtool check config` + `check rules` (v3.5.0) | OK, 9 rules |
| `amtool check-config` (v0.28.1) | OK |
| kubeconform `-strict` | 16/16 resources valid |
| Every pinned image tag (`docker manifest inspect`) | all 13 exist |
| Every pinned Python package (pip resolve) | all resolve (docker 7.2.0, requests 2.34.2, redis 8.2.0, psycopg 3.3.10, ...) |
| Redis with the compose hardening, in a test container | **exits 127** (finding C1) |
| node-exporter mounts on Docker Desktop | **fails to create** (finding C2) |
| cAdvisor on Docker Desktop | runs, but **no per-container series** (finding M7) |
| Docker Bench image vs Docker 29 | **client API 1.38 rejected** (finding H4) |
| non-root write to a Windows bind mount | works (files appear as `root:root 0777`), so `chown` is unnecessary on Desktop |
| container IP after kill+start and rm+recreate | unchanged in the test (stale NGINX upstream is unlikely; re-checked in Phase 3) |

## Findings

Severity: **critical** = the stack does not start · **high** = a script or test fails outright ·
**medium** = wrong on some platforms or risky · **low** = cleanup, docs or hardening.

| ID | Sev | File:line | What is wrong | Proposed fix | Status |
|---|---|---|---|---|---|
| C1 | critical | docker-compose.yml:78-91 | `cache` runs as root with `cap_drop: ALL`. The Redis entrypoint switches to the `redis` user with `setpriv`, which needs CAP_SETUID/SETGID, so the container exits 127 (`setpriv: setresuid failed`). `api` waits for `cache` to be healthy and `web` waits for `api`, so **the shop never starts, on Linux and on Desktop**. | Add `user: "999:1000"` (the image's `redis` user). The entrypoint then skips the user switch. Tested: runs and answers PONG with read-only rootfs + `cap_drop: ALL`. | fixed: `user: "999:1000"` |
| C2 | critical (my OS) | docker-compose.yml:180-188 | node-exporter mounts `/:/host:ro,rslave`. On Docker Desktop `/` is not a shared mount: `path / is mounted on / but it is not a shared or slave mount`. `docker compose up` stops at this error. | New override `docker-compose.desktop.yml` that replaces the mount with `/:/host:ro`. `init.sh` selects it automatically when not on Linux. The Linux/VM path is unchanged. | fixed: `docker-compose.desktop.yml`; init.sh adds it via `COMPOSE_FILE` in `.env` |
| H1 | high (my OS) | scripts/init.sh:19-21 | `sudo chown/chmod` on Windows calls *Sudo for Windows* (UAC prompt, no `chown`). Not needed there: Desktop bind mounts are world-writable. | Run the `chown`/`chmod` block only on Linux; print a note elsewhere. | fixed: chown only on Linux |
| H2 | high (my OS) | chaos/chaos.sh:40-42 | `drift` and `bad-deploy` write with `sudo tee`; same Windows problem. | Small helper: write with plain `tee` if the file is writable, otherwise `sudo tee` (Linux VM). | fixed: `write_broken_web_conf` helper |
| H3 | high | (missing) `.gitattributes` | This machine has `core.autocrlf=true`. Once committed, a Windows checkout turns every `*.sh` into CRLF: bash fails with `$'\r': command not found`, and `cut -d= -f2` on `.env` returns the token with a trailing `\r`, so every chaos call gets a 403. | Add `.gitattributes`: `* text=auto eol=lf` (plus `*.png binary` style safety). | fixed: `.gitattributes` |
| H4 | high | security/audit.sh:13-19 | `docker/docker-bench-security` was last built with Docker 18.06 (API 1.38). Docker 29 needs API ≥ 1.44, so every check errors. That includes the VM, because `provision.sh` installs the current docker-ce. | Run Docker Bench from its pinned git source (v1.6.0) inside the current `docker:cli` image, with the same read-only host mounts. | fixed: `security/docker-bench.Dockerfile` (docker:29-cli + Docker Bench v1.6.1) |
| H5 | high | responder/phoenix/diagnose.py:98-102 | `os.statvfs` is POSIX-only. 2 of the 24 unit tests fail on Windows. | Use `shutil.disk_usage` (portable, same numbers on Linux). Add a unit test for `disk_usage`. | fixed: `shutil.disk_usage` + test |
| H6 | high (my OS) | vm/create-vm.sh:19, vm/snapshot.sh:18 | Both call `VBoxManage`, which is not on PATH in Git Bash on Windows, so they fail at the first line. | If `VBoxManage` is missing, use `$VBOX_MSI_INSTALL_PATH` or `C:\Program Files\Oracle\VirtualBox\VBoxManage.exe`. | fixed: auto-detect in create-vm.sh and snapshot.sh (tested: `snapshot.sh list` reaches VBoxManage) |
| M1 | medium (my OS) | security/audit.sh:13-24, tests/e2e-sandbox/up.sh:20-26 | Git Bash rewrites `-v /etc:/etc:ro` into Windows paths (MSYS path conversion), so the Docker mounts break. | `export MSYS_NO_PATHCONV=1` at the top of the scripts that pass container paths to `docker`. | fixed: `MSYS_NO_PATHCONV=1` (audit.sh, up.sh) |
| M2 | medium | scripts/verify.sh:32-41, chaos/chaos.sh:51-59 | Both need `jq`, which is not installed here. verify.sh reports 6 false FAILs; chaos.sh dies at `follow`. | Check prerequisites at the start with a clear message (`winget install jqlang.jq` / `apt install jq`). | fixed: prerequisite check in init/verify/chaos |
| M3 | medium | scripts/init.sh:32, k8s/phoenix-k8s.sh:30 | `hostname -I` exists only on Linux. In Git Bash it fails, and with `pipefail` init.sh exits 1 after starting the stack, without printing the URLs. | Fall back to `localhost` when `hostname -I` fails. | fixed: falls back to `localhost` |
| M4 | medium (my OS) | vm/create-vm.sh:26 | `--nested-hw-virt on` is not supported when VirtualBox runs on top of Hyper-V (VBS is running here), so the VM may refuse to start. Docker/k3s in the guest do not need it. | Make it opt-in: `NESTED_VIRT=1`. | fixed: `NESTED_VIRT=1` opt-in |
| M5 | medium (my OS) | vm/create-vm.sh:44-49 | Looks for `vboxnet0`, the Linux/macOS name. On Windows the adapter is called `VirtualBox Host-Only Ethernet Adapter` (it exists, 192.168.56.1), so the script creates one extra adapter on every run (admin prompt). | Reuse any existing host-only interface; create one only if none exists. | fixed: reuses the first host-only adapter |
| M6 | medium | docker-compose.yml:124,142-143,153 | Prometheus (`--web.enable-lifecycle` = unauthenticated `/-/quit`), Alertmanager and the responder (`POST /incidents/<svc>`, `POST /alerts` restart containers without auth) are published on `0.0.0.0`. On a laptop on campus Wi-Fi anyone on the LAN can use them. | Remove the unused `--web.enable-lifecycle`; make the admin ports' bind address configurable (`PHOENIX_BIND`, default `0.0.0.0` because VirtualBox NAT forwarding needs it; `127.0.0.1` recommended on a laptop). | fixed: `PHOENIX_BIND` (init.sh sets 127.0.0.1 on Desktop); `--web.enable-lifecycle` removed |
| M7 | medium (my OS) | docker-compose.yml:167-178, alert.rules.yml:13-18,30-37 | On Docker Desktop cAdvisor only sees the top-level `/docker` cgroup: no `name` label, so `ContainerOOMKilled`, `ContainerMemoryNearLimit` and 2 dashboard panels are empty. | Won't fix (platform limitation). Documented. The responder detects OOM independently through Docker's `OOMKilled` flag. | won't fix: Docker Desktop limitation, documented in the override file and docs/GUIDE.md |
| M8 | medium | README.md:59-75, DEMO.md:24 | The README timings come from the sandbox config (`tests/e2e-sandbox/phoenix-test.yml`: 2 s watchdog, 1 s verify) with stand-ins for NGINX/Postgres, not from `responder/phoenix.yml` (5 s / 2 s). "Detected in 2 s" (DEMO) is not possible with the shipped config (expect 5-10 s). | Replace with the numbers measured in Phase 3 (docs/RESULTS.md) and say which config produced them. | fixed in Phase 3/4: measured numbers in docs/RESULTS.md, README/DEMO updated |
| M9 | medium | tests/e2e-sandbox/up.sh:9-26 | Not reproducible: needs `baseline/`, `runtime/`, `reports/` and four `phoenix-test/*` images that nothing in the repo builds. | Add the missing setup to `up.sh` (create the dirs, build the 4 images from the repo + stand-ins). | fixed: up.sh builds its images and dirs; refuses to run next to the real stack |
| M10 | medium | k8s/phoenix-k8s.sh:24-30 | `deploy` only works on k3s (`sudo k3s ctr images import`). | Detect the cluster: k3s → import; kind → `kind load`; minikube → `minikube image load`; Docker Desktop → images are shared already. | fixed: `load_images` detects k3s / kind / minikube / docker-desktop |
| M11 | medium | vm/provision.sh:38-42 | Docker writes its own iptables rules ahead of ufw, so published ports are reachable even if ufw denies them. "Default deny" gives a false sense of safety for 3000/9090/9093/9095. | Document it in provision.sh and GUIDE; `PHOENIX_BIND` (M6) can pin admin ports to the host-only IP. | documented (provision.sh comment + GUIDE); `PHOENIX_BIND` is the mitigation |
| L1 | low | responder/phoenix/playbooks.py:78-79 | Dead code: a second `prune_images` branch that can never run (handled at line 50). | Delete. | fixed + regression test |
| L2 | low | responder/phoenix/server.py:61-66 | `/incidents` iterates `engine.active` / `engine.history` without the lock; a concurrent incident can raise `dictionary changed size during iteration` (HTTP 500). | Take a snapshot under `engine.lock`. Unit test. | fixed + test |
| L3 | low | responder/phoenix/engine.py:243 | If the report cannot be written (e.g. `reports/` not writable because init.sh was skipped), the exception escapes the incident thread; the report is lost with only a traceback. | `try/except OSError` + clear log line. Unit test. | fixed + test |
| L4 | low | app/api/app.py:157-165 | A non-numeric `quantity` or an unknown `product_id` returns 500 (and counts toward `ApiHighErrorRate`). | Validate and return 400. | fixed + `app/api/tests/test_app.py` (8 tests) |
| L5 | low | app/web/index.html:37 | Product names are inserted with `innerHTML` (XSS if product data ever becomes user-controlled). | Build rows with `textContent`. | fixed: rows built with `textContent` |
| L6 | low | monitoring/prometheus/alert.rules.yml:13-18 | With `restart: no` the OOM-killed API container stays dead, cAdvisor drops its series, and `increase()` often never sees the event, so the alert rarely fires. | Won't fix: the watchdog detects OOM first anyway. Documented. | won't fix: the watchdog detects OOM first; documented |
| L7 | low | README.md:72 vs chaos/chaos.sh:28 | "S10" means "Alertmanager webhook" in the README and "CPU saturation" in chaos.sh. | Rename in README to match the chaos scenarios. | fixed in Phase 4 README rewrite (scenario IDs = chaos.sh IDs) |
| L8 | low | .gitignore | Missing `*.pyc`, `node_modules/`, `.DS_Store`, `.vscode/` (requested). | Add. | fixed |
| L9 | low | docker-compose.yml:129 | The responder mounts the whole host `/` read-only, only for disk usage. On Desktop it reports 0 % (meaningless). | Won't fix (needed for the disk-pressure scenario on the VM). Documented. | won't fix: needed for disk-pressure detection on the VM; documented |
| L10 | low | vm/create-vm.sh:44, security/audit.sh:33, vm/provision.sh:18 | shellcheck SC2337 (`grep -q` in a pipe under `pipefail` can race) and SC1091 (info). | Use `grep -q ... <<<"$(cmd)"`; add `# shellcheck source=/dev/null`. | fixed: shellcheck clean (also a new SC2337 in up.sh) |
| L11 | low | docker-compose.yml:58-213 | Log rotation (`max-size 10m`) is set on only 4 of 12 services. The VM's daemon.json covers the rest, Docker Desktop does not. | Apply the same logging options to all services via a shared anchor. | fixed: shared `x-logging` anchor on all 12 services |
| L12 | low | DEMO.md:43 | "no arbitrary images" is true of the responder's *code*, but the proxy (CONTAINERS + IMAGES + POST) would allow it. An honest answer is safer in the oral defence. | Reword. | fixed: honest answer in DEMO.md |
| L13 | low | security/audit.sh:24 | `aquasec/trivy:latest` is unpinned, so results can change between runs. | Pin a version. | fixed: `aquasec/trivy:0.68.1` |

## Findings from the live run (Phase 3)

These only showed up with the real stack running; the sandbox and unit tests could not reveal them.

| ID | Sev | File:line | What is wrong | Fix | Status |
|---|---|---|---|---|---|
| N1 | critical | responder/phoenix/engine.py (`run_forever`) | `baseline_all()` ran outside the try/except. After `docker compose restart` (or a VM reboot) the socket proxy was not accepting connections yet, the exception **killed the watchdog thread**, and `/health` still answered "alive": no detection at all, silently. Reproduced live. | Retry inside the loop; record `last_tick`; `/health` returns 503 if the watchdog has not completed a pass for 3 intervals (min 30 s), so the Docker HEALTHCHECK marks the responder unhealthy. | fixed + 2 tests; re-tested live (error logged once, watchdog recovered, all services `up`) |
| N2 | high | responder/phoenix/diagnose.py (last branch) | If the service was healthy again when diagnosed, the diagnosis was still `unresponsive` and the playbook **restarted a healthy container**. Seen live at first start. The same would happen for every Alertmanager alert that arrives after the watchdog already fixed the fault: a second, needless outage. | New cause `transient`: verify only, no action; if verification fails, re-diagnose and recover normally. | fixed + 3 tests |
| N3 | medium | responder/phoenix/engine.py (`tick`) | Startup race: the responder starts before `web` (web waits for api to be healthy), so the watchdog opened an incident for a service that was simply still booting. | `watchdog.startup_grace_seconds: 120`: a service never seen healthy is not counted as failing during the first 120 s. A failure after its first healthy probe is handled immediately. | fixed + 3 tests; re-tested live (no false incident after restart) |
| N4 | high | app/web/Dockerfile:3 | Trivy: `phoenix/web` has **78 HIGH + 3 CRITICAL** fixable CVEs, all from the old base `nginx-unprivileged:1.27-alpine` (Alpine 3.21.3: openssl, musl, libxml2, ...). api and responder have 7 HIGH each. | Newer base image plus Alpine security updates at build time (1.28 tried first: still 19, all in nginx 1.28.2). | fixed: base `nginx-unprivileged:1.30-alpine` + `apk upgrade` at build. 81 → 6 (remaining 6 in nginx 1.30.6, fix 1.30.7 not yet published) |
| N6 | medium | scripts/verify.sh (db isolation check) | "db NOT reachable from the host" tested whether *anything* listens on 127.0.0.1:5432. On this laptop a PostgreSQL installed on Windows does, so the check failed although the Phoenix db is isolated. | Test the claim itself: `docker port phoenix-db` is empty and `phoenix-backend` is `Internal`. | fixed; verify.sh 18/18 |
| N7 | medium | vm/create-vm.sh (printed next steps) | `scp -r .` copied the laptop's `.env` into the VM, including `COMPOSE_FILE` (desktop override) and `PHOENIX_BIND=127.0.0.1`. The VM would then bind the admin ports to its own localhost, and the VirtualBox NAT forwards could not reach them. | Copy with `tar --exclude=./.env --exclude=./runtime --exclude=./reports ...` so init.sh creates a fresh Linux `.env` in the VM. | fixed |
| N8 | low | chaos/chaos.sh | jq for Windows ends lines with CRLF. Comparisons happened to still work, but the output was garbled. | Small `jq` wrapper that strips `\r`. | fixed |
| N5 | low | security/audit.sh | The summary counted every `[WARN]` line (144), including per-container detail lines; the real number of failed checks is 32. Also: Docker Bench v1.6.1 cannot parse Docker 29's `docker images` output (section 6 prints `no such object`). | Count numbered checks only; print a note about section 6. | fixed |

## Checks after the fixes (Phase 2)

| Check | Result |
|---|---|
| responder `pytest -q` | **36 passed** (24 original + 4 for Phase 2 fixes + 8 for Phase 3 findings N1-N3), also on Windows |
| api `pytest -q` (new) | **8 passed** (the same tests fail 4/8 on the original code) |
| new responder tests on the ORIGINAL code | 3 of 4 fail, as they should (the L1 test only guards against regressions) |
| `docker compose config -q`, base and base + desktop override | OK |
| shellcheck, all 9 scripts | clean |
| promtool (config + 9 rules), amtool, kubeconform (16/16) | OK |

## Verified OK (no change needed)

- **Socket proxy permissions** cover every call in `docker_ops.py`. Inspect/logs/start/restart/unpause/update/create/remove (`DELETE` is allowed because `POST=1` enables all write methods) → `CONTAINERS`. Network get/connect → `NETWORKS`. Image prune → `IMAGES`. Build-cache prune → `BUILD`. API version negotiation → `VERSION` (on by default). To be proven live in Phase 3.
- **Web healthcheck**: `nginx-unprivileged:1.27-alpine` has `/usr/bin/wget` (busybox) and runs as uid 101.
- **Alert labels**: every `action: auto-recover` alert carries a `service` label that the responder knows. `ServiceProbeFailed` gets `web/api/db/cache` from the scrape config, `ContainerOOMKilled` derives it with `label_replace`, and `HostDiskPressure` uses `host`, which the engine handles specially.
- **Cross-references**: container names, network names, ports, the Grafana datasource uid and the responder's mount paths (`/phoenix/managed/web`, `/phoenix/baseline/web`, `/reports`, `/hostfs`) all match between compose, phoenix.yml, prometheus.yml and the dashboard.
- **Secrets**: `.env` is git-ignored; `.env.example` and the k8s Secret contain only `change-me` placeholders.

## Not verifiable in Phase 1 (will be tested live in Phase 3)

- `recreate` from a baseline against Docker 29 (multi-network create, inspect-to-create field compatibility).
- Whether NGINX keeps working after the API container is restarted or recreated (stale upstream IP).
- Real MTTD/MTTR with the shipped `phoenix.yml` and real images.
