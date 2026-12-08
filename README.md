# Operation Phoenix: a small IT company that heals itself

CSCI 3711 practical project (UACS), team of 5.

**The story.** *Phoenix IT* sells managed IT services. Its online shop runs in
**Docker containers**, and its backups go to a **KVM virtual machine**. One web
page, the **Control Room**, shows everything live. You click a button (twice) to break
something (kill a container, freeze the VM...), and Phoenix finds the problem,
picks the right fix, checks that it worked, and writes a report. Nobody has to
touch a keyboard.

![Control Room](docs/img/control-room.png)

## What is inside

| Part | Technology | What it does |
|---|---|---|
| `web` | NGINX container | the shop website |
| `api` | Python/Flask container | catalogue and orders |
| `db` | PostgreSQL container | customers' orders |
| `responder` | Python container | the healer + the Control Room page (port 9095) |
| `socket-proxy` | HAProxy container | lets the responder use only the Docker API calls it needs |
| `backup-vm` | KVM/QEMU virtual machine via libvirt | stores the database backups |

```
             you (browser)
        :8080 |        | :9095
         +----v--+  +--v-----------------+         +---------------------+
         |  web  |  |     responder      |-virsh-->|  backup-vm (KVM)    |
         +---+---+  |  watch, diagnose,  | libvirt |  Ubuntu 24.04       |
             |      |  fix, verify,      |  socket |  /backups/*.sql.gz  |
         +---v---+  |  report            |         +----------^----------+
         |  api  |  +--+-------------+---+                    |
         +---+---+     | Docker API  |               backup.sh (systemd timer)
             |      +--v-----------+ |                 pg_dump -> rsync/SSH
         +---v---+  | socket-proxy | |                        |
         |  db   |<-+--------------+-+------------------------+
         +-------+
```

## Quick start (Ubuntu 24.04)

```bash
./phoenix.sh install          # once: Docker + KVM/libvirt (then log out and in again)
./phoenix.sh up               # build + start the 5 containers
./vm/phoenix-vm.sh create     # once: create the backup VM (~3 min, downloads Ubuntu cloud image)
./backup/backup.sh            # first backup to the VM
./backup/install-timer.sh     # automatic backup every 10 minutes
./phoenix.sh verify           # every check, PASS/FAIL
```

Open **http://localhost:9095** (Control Room) and **http://localhost:8080** (shop).

## The buttons (what breaks and how Phoenix heals it)

| Button | What it does | Phoenix sees | Phoenix does |
|---|---|---|---|
| api: Kill | `docker kill` | crashed (exit 137) | start it |
| api: Delete | `docker rm -f` | container missing | re-create it from the saved spec |
| api: Hang | API deadlocks | running but not answering | restart |
| api: Leak memory | API eats RAM | killed by the OOM killer | raise memory limit + restart |
| db: Stop | `docker stop` | stopped (and api fails because of it) | start db, then re-check api |
| web: Freeze | `docker pause` | paused | unpause |
| web: Break config | a wrong line in nginx config | config differs from the known-good copy | restore config + restart |
| backup-vm: Power off | `virsh destroy` | VM shut off | `virsh start` (if that fails: revert snapshot) |
| backup-vm: Freeze | `virsh suspend` | VM paused | `virsh resume` (if that fails: reset) |

## Where things are

| Path | What |
|---|---|
| `phoenix.sh` | one command for install / up / status / verify / logs / down / reset |
| `responder/` | the healer (Python): `phoenix/engine.py` is the loop, `playbooks.py` the fixes, `vm_ops.py` the KVM part, `static/control_room.html` the page |
| `vm/phoenix-vm.sh` | create and manage the KVM backup VM (virsh, snapshots, live resize, stats) |
| `backup/` | `backup.sh`, `restore.sh`, `drill.sh` (disaster-recovery test), `install-timer.sh` (systemd timer) |
| `security/check.sh` | hardening check of the containers and the VM |
| `scripts/verify.sh` | end-to-end check (`./phoenix.sh verify`) |
| `reports/` | one Markdown + JSON report per incident |
| `DEMO.md` | the 12-minute live demo, one part per team member |
| `docs/GUIDE.md` | how it works and every command, explained |
| `docs/RESULTS.md` | measured results |
| `AUDIT.md` | the audit of the original project and what was fixed |

## Security in one paragraph

Every container runs without root where possible, with a read-only filesystem,
no Linux capabilities and a memory limit. The database is on an internal network
with no route to the internet and no port on the host. The responder never gets
the raw Docker socket, only a filtered proxy. The shop and the Control Room listen
on `127.0.0.1` only. Secrets are generated into `.env` (mode 600) and never
committed. The VM accepts SSH keys only. Run `./security/check.sh` to see it.

## AI disclosure

This project was built with help from an AI assistant (Claude). See the
"LLM tools reflection" chapter in `docs/Operation-Phoenix.docx` and the last slide
of the presentation for what it suggested, what we changed, and how we checked it.
