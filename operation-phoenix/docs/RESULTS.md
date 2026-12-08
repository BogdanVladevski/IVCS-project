# Operation Phoenix: measured results

## Where these numbers come from

| | |
|---|---|
| Date | 2026-12-08 |
| Machine | the development PC: Windows 11 + Docker Desktop (WSL2) |
| Stack | the 5 containers of `docker-compose.yml` (version 2.0.0) |
| How | every Control Room button pressed through `POST /api/chaos/<action>`, then waiting until the incident was closed; numbers read from `GET /incidents` |
| Not measured here | **the KVM backup VM**: Windows has no KVM/libvirt. The VM part must be measured on the Ubuntu laptop (section 4). |

The development PC is not the demo laptop, so on Ubuntu the times may differ a bit.

## 1. Container healing (2 runs × 7 buttons, fresh responder)

| Button | What Phoenix diagnosed | What it did | Detection (s) | Time to heal (s) |
|---|---|---|---|---|
| api: Kill | container crashed (exit 137) | start | 5.6 / 5.6 | 3.6 / 3.7 |
| db: Stop | db stopped | start | 8.2 / 8.2 | 3.4 / 3.4 |
| (same) | api failing because db is down | waited for the db fix | 8.2 / 8.2 | 7.2 / 7.2 |
| web: Freeze | container paused | unpause | 5.1 / 5.1 | 12.4 / 12.4 |
| api: Hang | running but not answering | restart | 5.1 / 5.1 | 8.9 / 8.9 |
| api: Memory leak | killed by the OOM killer | raise memory limit + restart | 5.6 / 5.2 | 3.7 / 3.6 |
| web: Break config | config differs from the known-good copy | restore config + restart | 0 / 0 | 3.9 / 3.9 |
| api: Delete | container missing | re-create from saved spec | 5.2 / 5.6 | 3.7 / 3.8 |

**16 incidents, 16 healed automatically, 0 needed a human.
Median time to heal: 3.8 s.** A first run of the same 7 buttons gave the same
picture (8/8 healed, median 3.8 s).

How to read it:
- *Detection* = first failed check → incident opened. With a check every 2 s
  and 2 failures needed, plus a 3 s timeout for hangs, about 5 s is expected.
- *Time to heal* = incident opened → 3 healthy checks in a row.
- **Break config** has detection 0: the changed file is found *before* any
  customer sees an error (a latent fault).
- **Freeze** is the slowest (12.4 s): while the website was paused, Docker's own
  health check marked it *unhealthy*. After unpausing, Phoenix waits until Docker's
  next health check (every 10 s) says healthy again before it calls it fixed. That
  is on purpose: "the process answers" alone is not enough.
- **db Stop** shows the correlation: two incidents (db and api), but only one
  action (start db). The api incident waited and then confirmed api was fine.

## 2. Other checks on the development PC

| Check | Result |
|---|---|
| Unit tests, responder (`pytest`) | 55 passed (includes 19 new tests for the VM ladder and the Control Room, with a fake libvirt) |
| Unit tests, API | 8 passed |
| `./phoenix.sh verify` | 18 passed, 1 failed, 1 skipped. The failure is "last backup succeeded": the backup could not reach a VM because there is none on this PC, which is the correct answer. The VM checks are skipped for the same reason. |
| `./security/check.sh` | 28 passed, 8 warnings, 0 failed. Warnings: postgres and socket-proxy need root / a writable filesystem; `.env` permissions cannot be set on Windows (NTFS) |
| `./backup/backup.sh` | dump + gzip check OK (1.6 KB); copy to VM correctly reported as failed ("backup VM not running") |
| `./backup/drill.sh --yes --local` | **PASSED**: tables dropped, shop returned HTTP 500, restored in 1.2 s, 20/20 orders and 6/6 services back, shop HTTP 200 |
| Control Room in Chrome | renders, updates every second, buttons work (screenshots in `docs/img/`) |

## 3. Something we found while measuring

The first start on the development PC opened a **disk pressure** incident every
2 seconds: the PC's C: drive really was 97 % full. Two things came out of it:
- The disk playbook did its job and freed 16.6 GB of unused Docker build cache and
  dangling images (no containers, volumes or data).
- It also showed a bug: after giving up (escalating to a human), the watchdog
  opened the same incident again on the next check. Fixed: after an escalation
  the same service gets no new incident for 5 minutes (`quiet_after_escalation_seconds`),
  with a unit test.

## 4. To measure on the Ubuntu laptop (not done yet)

Run these on the demo laptop and fill in the table. Do **not** copy numbers from above.

```bash
./vm/phoenix-vm.sh create
./phoenix.sh verify                  # the KVM checks must PASS, not SKIP
# press backup-vm -> Power off, then -> Freeze in the Control Room, 3 times each
curl -s localhost:9095/incidents | jq -r '.recent[] | select(.service=="backup-vm") | [.diagnosis.cause, ([.actions[].name]|join(",")), .metrics.mttr_seconds] | @tsv'
./backup/drill.sh --yes              # restore from the VM this time
```

| Test | Result |
|---|---|
| VM power off → start: time to heal | |
| VM freeze → resume: time to heal | |
| Disaster-recovery drill from the VM | |
| `./phoenix.sh verify` on Ubuntu | |
