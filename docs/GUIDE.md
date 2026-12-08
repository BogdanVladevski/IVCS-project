# Operation Phoenix: guide

How every part works, the commands behind it, and how to defend it in the oral
exam. For the 12-minute demo script see [../DEMO.md](../DEMO.md); measured
numbers are in [RESULTS.md](RESULTS.md).

## 1. Requirements

| Need | Why |
|---|---|
| Ubuntu 24.04 (laptop or desktop) | the demo machine |
| CPU with virtualization (Intel VT-x / AMD-V) enabled in the BIOS | KVM; check with `ls /dev/kvm` |
| 8 GB RAM, 15 GB free disk | 5 small containers (~250 MB RAM) + VM (1-2 GB) + images |
| Internet once | Docker images, Ubuntu cloud image (~600 MB) |

`./phoenix.sh install` installs: `docker.io`, `docker-compose-v2`, `qemu-kvm`,
`libvirt-daemon-system`, `libvirt-clients`, `virtinst`, `cloud-image-utils`,
`jq`, `curl`, and adds you to the `docker`, `libvirt` and `kvm` groups.
**Log out and in again** afterwards, otherwise the groups are not active.

## 2. Setup, step by step

```bash
git clone https://github.com/BogdanVladevski/IVCS-project.git
cd IVCS-project
./phoenix.sh install            # once, asks for your sudo password
# log out, log in
./phoenix.sh up                 # .env with random passwords, build, start, wait until healthy
./vm/phoenix-vm.sh create       # once, ~3 minutes
./backup/backup.sh              # first backup
./backup/install-timer.sh       # backups every 10 minutes from now on
./phoenix.sh verify             # all PASS
```

What `./phoenix.sh up` does:
1. creates `.env` from `.env.example` with random passwords (`chmod 600`),
   and writes your user id and the `libvirt` group id into it;
2. copies the known-good nginx config to `runtime/web/` (the copy the website really uses);
3. `docker compose up -d --build`;
4. waits until every container reports *healthy*.

## 3. The self-healing loop (Bogdan)

File: `responder/phoenix/engine.py`. Every 2 seconds the **watchdog** checks each service:

| Service | Check |
|---|---|
| web | HTTP `GET http://web:8080/healthz` |
| api | HTTP `GET http://api:8000/ready` (only OK if the database answers too) |
| db | TCP connection to port 5432 |
| backup-vm | `virsh qemu-agent-command phoenix-backup '{"execute":"guest-ping"}'`: the OS inside the VM must answer |

Two failed checks in a row open an **incident**, which goes through 5 steps:

1. **Detect**: the watchdog (or a manual trigger).
2. **Diagnose** (`diagnose.py`): ask Docker / libvirt *why*. The order matters:
   missing → paused → killed for memory (OOM) → config changed → crash loop →
   exited → network → a dependency is down → hang. For the VM: missing → shut off → paused → guest not answering.
3. **Fix** (`playbooks.py`): each cause has a *ladder* of fixes, mildest first:

   | Cause | 1st try | 2nd try |
   |---|---|---|
   | crashed / stopped | start | re-create |
   | paused | unpause | restart |
   | OOM | raise memory 50 % (max 512 MB) + restart | re-create |
   | hang | restart | re-create |
   | missing | re-create from the saved spec | re-create |
   | config changed | restore the known-good file + restart | re-create |
   | network detached | reconnect | restart |
   | VM shut off | `virsh start` | `virsh snapshot-revert` |
   | VM paused | `virsh resume` | `virsh reset` |
   | VM not answering | `virsh reset` | `virsh snapshot-revert` |
   | VM missing | (nothing automatic: a human must run `vm/phoenix-vm.sh create`) | |

4. **Verify**: 3 healthy checks in a row (and Docker's own health must not be
   *unhealthy*). If not, the next rung of the ladder.
5. **Report**: `reports/INC-<date>-<service>.md` and `.json`: timeline,
   evidence, actions, timings. After 3 failed attempts → **escalate** to a human
   (and optionally a Slack/Teams webhook). A service that breaks 3 times in 10
   minutes is flagged as **flapping**: automatic healing would hide a real bug.

Safety features worth mentioning:
- **One incident per service** at a time; if api fails *because* db is down,
  the api incident waits for the db fix instead of restarting api for nothing.
- **Startup grace** (90 s): a service that has never been healthy yet is still booting, not broken.
- The **watchdog watches itself**: if its loop stops, `/health` returns 503 and
  Docker marks the responder unhealthy.
- After an escalation, no new incident for the same service for 5 minutes
  (otherwise it would page the human every 2 seconds).

Useful commands:
```bash
./phoenix.sh logs                                    # what the responder sees and does, live
ls -t reports/ | head                                # newest incident reports
curl -s localhost:9095/incidents | jq '.recent[0]'   # last incident as JSON
curl -s localhost:9095/metrics | grep phoenix_       # counters (Prometheus format)
```

## 4. Containers (Viktor)

`docker-compose.yml` defines 5 containers on 3 networks:

| Network | Members | Note |
|---|---|---|
| phoenix-frontend | web, api, responder | normal bridge |
| phoenix-backend | api, db, responder | `internal: true`: no route to the internet |
| phoenix-control | responder, socket-proxy | `internal: true`: only for Docker API calls |

Hardening on every container where the image allows it: `user` (not root),
`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`, `mem_limit`, log rotation.

The responder needs the Docker API to heal containers. Giving it
`/var/run/docker.sock` would be the same as giving it root on the laptop. Instead
it talks to **socket-proxy**, which only lets through the API groups that are
switched on (containers, networks, images, build).

Commands to show (also "not covered in lectures"):
```bash
docker compose ps                       # status + health
docker stats --no-stream                # CPU / memory / processes per container
docker top phoenix-api                  # processes inside a container
docker inspect phoenix-api --format '{{.State.OOMKilled}} {{.RestartCount}} {{.HostConfig.Memory}}'
docker events --filter container=phoenix-api   # live: kill/start/die events while pressing buttons
docker update --memory 384m --memory-swap 384m phoenix-api   # what the OOM fix does
docker network inspect phoenix-backend --format '{{.Internal}}'
```

## 5. The KVM backup VM (Mila)

`vm/phoenix-vm.sh create` builds the VM in these steps:
1. downloads the official **Ubuntu 24.04 cloud image** to `/var/lib/libvirt/images/` (once);
2. `qemu-img create -b ...`: a 10 GB **copy-on-write** disk on top of it (the base stays untouched);
3. **cloud-init** settings (`cloud-localds`): user `phoenix`, our SSH key, no
   passwords, install `qemu-guest-agent`, create `/backups`;
4. `virt-install --import`: 2 vCPUs (can go up to 4), 1 GB RAM (can go up to 2 GB);
5. waits for the guest agent, removes the cloud-init disk, reboots;
6. takes the snapshot **phoenix-baseline** (with RAM, so a revert comes back running).

Every command of the script, and the `virsh` command it runs:

| Script | virsh | What |
|---|---|---|
| `status` | `dominfo`, `domifaddr`, `snapshot-list` | state, CPUs, RAM, IP, snapshots |
| `info` | `qemu-agent-command ... guest-get-osinfo` | asks the guest OS, no network needed |
| `stats` | `domstats` | CPU time, memory balloon, disk and network counters |
| `start` / `stop` / `kill` | `start` / `shutdown` / `destroy` | boot, clean shutdown, pull the plug |
| `freeze` / `unfreeze` | `suspend` / `resume` | pause the whole VM in RAM |
| `snapshot` / `revert` | `snapshot-create-as` / `snapshot-revert --running` | save / go back |
| `mem 1536` | `setmem --live` | change RAM without reboot (memory balloon) |
| `cpus 3` | `setvcpus --live` | add a CPU without reboot (hotplug) |
| `ssh` | `domifaddr` + ssh | log in with the key |

How the responder (a container) controls the VM: docker-compose mounts the
host's libvirt socket `/var/run/libvirt` into it, runs it as your user id and
adds the host's `libvirt` group. That is the same permission you have in a
terminal, nothing more. If libvirt is not reachable, the backup-vm card says
*not available* and the containers keep working.

Why the **guest agent** for the health check and not ping/HTTP: it proves the
operating system inside the VM is alive (not just the QEMU process), and it goes
through libvirt, so it is not affected by firewall rules between Docker's and
libvirt's networks.

## 6. Monitoring: the Control Room (Boris)

Files: `responder/phoenix/static/control_room.html` (one HTML file, no external
libraries or web fonts, works offline) and `responder/phoenix/server.py`.

What is on the page, top to bottom:

| Part | Shows |
|---|---|
| Top numbers | incidents, how many healed automatically, median and last time to heal, last backup |
| Healing note | appears only while Phoenix is fixing something: the service, the cause and the action |
| Service cards | status (Healthy / Down / Healing / Not available), CPU %, memory, a CPU line for the last ~2 minutes, processes, break buttons |
| Time to heal chart | one bar per incident (newest in green, red if a human was needed) |
| Self-healing rate | the share of incidents fixed without a person |
| Incident timeline and backups | every incident with cause, action and time; backup and drill status |

A break button needs two clicks: the first click arms it (it turns red and says
"Click again" for 3 seconds), the second one breaks the service.

| Endpoint | What |
|---|---|
| `GET /` | the page; it asks `/api/status` every second |
| `GET /api/status` | every service: status, CPU %, memory, processes; incidents; KPIs; backup status |
| `GET /api/processes/<svc>` | `docker top` for one container |
| `POST /api/chaos/<action>` | the break buttons |
| `GET /incidents`, `/incidents/<id>` | incidents as JSON / one report as Markdown |
| `GET /metrics` | Prometheus-format counters and histograms |

Where the numbers come from:
- containers: Docker stats API (the same as `docker stats`). CPU % = CPU time used
  by the container ÷ CPU time of the whole machine in the same moment × number of CPUs.
- VM: `virsh domstats` (`cpu.time`, `balloon.current`, `balloon.unused`, `vcpu.current`).
- A background thread collects them every 2 s and keeps the last 60 CPU samples per
  service, so the page is always fast and the CPU lines are full even right after opening it.

Safety of the buttons: the page listens only on `127.0.0.1`; a button request
must be JSON and come from the page itself. Another website open in the same
browser cannot press them: browsers do not send cross-site JSON requests without
permission, and the server also checks the `Origin` header.

## 7. Automated administration (Jana)

**Backups** (`backup/backup.sh`):
1. `docker exec phoenix-db pg_dump --clean --if-exists` → gzip → `backups/files/phoenix-<time>.sql.gz`
2. `gzip -t`: the file is complete
3. `rsync` over SSH to the VM's `/backups` (all local copies, so after a VM revert the next run fills it again)
4. `backups/status.json`: what the Control Room shows

**Timer** (`backup/install-timer.sh`): a systemd *user* timer:
```bash
systemctl --user list-timers phoenix-backup.timer     # next run
systemctl --user start phoenix-backup.service         # run now
journalctl --user -u phoenix-backup -n 20             # output of the last runs
loginctl enable-linger $USER                          # optional: keep running when logged out
```

**Restore** (`backup/restore.sh`): fetches the newest backup *from the VM* with
`scp` and loads it into PostgreSQL. `--local` uses the copy on the laptop.

**Disaster-recovery drill** (`backup/drill.sh --yes`): backup → count rows →
`DROP TABLE` (the disaster) → the shop fails → restore from the VM → counts must
match and the shop must answer 200 → report in `backups/drills/`. A backup you
have never restored is not a backup. `--local` rehearses it without the VM.

**Hardening check** (`security/check.sh`): reads `docker inspect` for every
container (user, read-only, capabilities, no-new-privileges, memory limit,
ports), the networks, `.env` permissions, and `sshd -T` inside the VM.

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `permission denied ... docker.sock` | not in the `docker` group yet: log out and in |
| backup-vm card "Not available" | `virsh -c qemu:///system list --all` must work for your user; `id` must show `libvirt`; then `./phoenix.sh up` again (it reads the group id) |
| `vm create` hangs at "waiting for the guest agent" | `virsh console phoenix-backup` (exit with Ctrl+]) and look at cloud-init; without internet the agent package cannot be installed |
| `/dev/kvm missing` | enable VT-x / AMD-V in the BIOS |
| backup "VM not running" | `./vm/phoenix-vm.sh start`; `./vm/phoenix-vm.sh ip` must print an address |
| A container stays unhealthy | `docker compose logs <service>`; `./phoenix.sh down && ./phoenix.sh up` |
| Disk almost full (95 %) | the responder deletes dangling Docker images and build cache by itself; change the level with `PHOENIX_DISK_THRESHOLD` in `.env` |

## 9. Questions you may get in the oral exam

- *Why not just `restart: always`?* It restarts a crashed process, but it does not
  notice a hang, does not raise memory after an OOM, does not fix the database
  before the API, does not restore a wrong config, cannot touch a VM, and does not
  tell anyone what happened.
- *Why a VM and not another container for backups?* Isolation: a separate kernel
  and disk. If Docker or the containers are broken or compromised, the backups
  are somewhere else. It also lets us show KVM features: snapshots, live resize, guest agent.
- *Why is the responder allowed to control Docker? Isn't that dangerous?* Yes, so it
  only gets a filtered proxy, runs without root and capabilities, and listens only on localhost.
- *What if the responder itself dies?* Docker restarts it (`restart: unless-stopped`) and
  its health check fails if the watchdog loop stops.
- *How do you know a fix worked?* 3 healthy checks in a row, plus Docker's own health state.
