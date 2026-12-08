# Live demo: 5 people, about 12 minutes

Projector: the **Control Room** (http://localhost:9095) in a browser on the left
half of the screen, a **terminal** on the right half. Font size big (Ctrl + +).

## Before the class (10 minutes earlier)

```bash
./phoenix.sh up                   # all 5 containers healthy
./vm/phoenix-vm.sh start          # if the VM is not running yet
./backup/backup.sh                # so the Control Room shows a fresh backup
./phoenix.sh verify               # must end with "0 failed"
```

If the Wi-Fi is bad: nothing in the demo needs the internet once the images
are built and the VM exists.

---

## 1. Bogdan: the idea + the self-healing responder (3 min)

*Say:* "Phoenix IT runs its shop in containers and its backups on a KVM virtual
machine. Things break: processes crash, someone stops the wrong thing, a VM
freezes. Phoenix notices, decides what is wrong, fixes it, checks the fix, and
writes a report."

1. Show the Control Room: 4 service cards, all *Healthy*. "The responder checks every service every 2 seconds."
   Every break button needs **two clicks** (the first one arms it and turns red), so nothing breaks by accident.
2. Click **api → Kill** twice. The status goes *Down* (red), then *Healing* (amber, with a
   note at the top saying what Phoenix is doing), then *Healthy* (green).
   Point at the timeline: *container crashed → start → healed in ~4 s*.
3. Click **api → Hang**. "Now the process is still running but does not answer. A
   simple restart policy would not notice. Phoenix sees *unresponsive* and restarts it."
4. Terminal: `ls reports/ | tail -3` then `cat reports/INC-...-api.md | head -30`:
   the report says what broke, the evidence, what was done, and the timing.
5. Explain the loop in one sentence: **detect → diagnose → fix → verify → report**,
   and if the first fix does not work it tries the next one, then calls a human.

## 2. Viktor: containers, the shop (2 min)

1. Terminal: `docker compose ps` (5 containers), `docker stats --no-stream`.
2. Open the shop (http://localhost:8080), order "Help Desk Support".
3. `docker inspect phoenix-api --format '{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}} {{.Config.User}}'`:
   read-only, no capabilities, not root.
4. `docker network inspect phoenix-backend --format '{{.Internal}}'` → `true`:
   the database cannot reach the internet and is not reachable from the laptop.
5. Click **api → Delete** (`docker rm -f`). Phoenix re-creates it from the saved
   spec. `docker ps` shows a brand-new container ID.
6. Click **db → Stop**. Watch two incidents: db (fixed with *start*) and api
   (waits for db, then is fine). "It fixes the cause, not the symptom."

## 3. Mila: the KVM backup VM (2.5 min)

1. `./vm/phoenix-vm.sh status`: state, vCPUs, memory, guest agent, IP, snapshots.
2. `./vm/phoenix-vm.sh info`: "this asks the operating system *inside* the VM
   for its name and version through the QEMU guest agent, without network or SSH."
3. **Live resize**: `./vm/phoenix-vm.sh mem 1536`, then the backup-vm card in the Control Room
   shows the new memory. No reboot.
4. Click **backup-vm → Power off** (`virsh destroy` = pulling the plug). Down,
   Healing, Healthy: Phoenix ran `virsh start` and waited until the guest agent answered.
5. Click **backup-vm → Freeze** (`virsh suspend`). Phoenix runs `virsh resume`.
6. `./vm/phoenix-vm.sh snapshots`: "if starting the VM does not help, Phoenix
   reverts it to this known-good snapshot."

## 4. Boris: monitoring, the Control Room (2 min)

1. Explain a service card: status, CPU and memory (from `docker stats` for
   containers, `virsh domstats` for the VM), number of processes.
2. Click **Processes** on the api card: the processes inside the container
   (`docker top`). Compare in the terminal: `docker top phoenix-api`.
3. Click **api → Leak memory**. The API grabs 32 MB every 0.2 s; within about
   2 seconds the kernel kills it (OOM, out of memory). Phoenix reads *OOMKilled*
   from Docker, raises the limit by 50 % and restarts: the memory number shows the new limit.
4. Show the numbers at the top (incidents, healed, median time to heal), the bar chart
   of time to heal per incident, and the self-healing rate gauge.
5. Terminal: `curl -s localhost:9095/api/status | jq '.kpis'`: the same data as JSON.

## 5. Jana: automated administration (2.5 min)

1. `systemctl --user list-timers phoenix-backup.timer`: the backup runs every 10
   minutes by itself (systemd timer, the modern cron).
2. `journalctl --user -u phoenix-backup -n 10`: what the last automatic run did.
3. `./backup/backup.sh` live: pg_dump → gzip check → copy to the VM over SSH.
   The Control Room's backup panel updates.
4. **Disaster-recovery drill**: `./backup/drill.sh --yes`. It deletes the shop's
   tables (the shop shows an error), restores from the VM, and checks the numbers
   match. Show the result line: *PASSED, restored in X s*.
5. Click **web → Break config** (a wrong line in the nginx config, as a person
   might do by hand). Phoenix notices the file changed, puts back the known-good copy.
6. `./security/check.sh`: the hardening report.

## End (30 s, Bogdan)

`./phoenix.sh verify` → everything PASS. "We broke 9 different things; the
system healed all of them by itself and kept a report of each."

---

## If something goes wrong during the demo

| Problem | Do this |
|---|---|
| A service stays *Down* | `./phoenix.sh logs` shows what the responder is doing; `docker compose up -d` brings everything back |
| backup-vm says "not available" | `virsh list --all`; `./vm/phoenix-vm.sh start`; check you are in the `libvirt` group (`id`) |
| An incident says "needs a human" | That is the escalation feature. `./phoenix.sh up` fixes containers, `./vm/phoenix-vm.sh revert` fixes the VM |
| Backup fails | `./vm/phoenix-vm.sh ip` must print an address; `./vm/phoenix-vm.sh ssh` must log in |
| Start from zero | `./phoenix.sh down && ./phoenix.sh up` |
