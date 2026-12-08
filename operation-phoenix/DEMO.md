# Operation Phoenix: live demo script (≈ 12 minutes)

## Before class (30 min earlier)

1. Start the VM: `VBoxManage startvm phoenix-vm --type headless`
2. SSH in: `ssh -p 2222 phoenix@127.0.0.1` → `cd operation-phoenix`
3. `./scripts/verify.sh` → everything **PASS**. If not: `docker compose up -d` and re-check.
4. Clear old reports: `sudo rm -f reports/*.md reports/*.json` (on the laptop: without `sudo`)
5. Open browser tabs: Shop `localhost:8080`, Grafana `localhost:3000` (dashboard
   *Operation Phoenix*, refresh 5s, last 15 min), Alertmanager `localhost:9093`,
   Responder `localhost:9095/incidents`.
6. Terminal layout: left = commands, right = `docker logs -f phoenix-responder`.
7. **Fallback:** if the VM fails, run the same stack on a laptop with Docker Desktop
   (`./scripts/init.sh`, see docs/GUIDE.md). Stop it before starting the VM: both use ports
   8080/3000/9090/9093/9095. Last resort: the recorded screen capture and the measured
   reports in docs/RESULTS.md.

## Script

| Time | Who | Do | Say |
|---|---|---|---|
| 0:00 | Bogdan | Show the shop, place an order | "A small IT services company sells backups, help desk and hosting through this shop, running on one Linux server. Our goal: when it breaks, it fixes itself." |
| 0:45 | Mila | `VBoxManage showvminfo phoenix-vm --machinereadable \| grep -E 'cpus\|memory\|nic'` and `./vm/snapshot.sh list` | "Everything runs in a VirtualBox VM: 4 vCPU, 6 GB, NAT for internet + host-only for management. The baseline snapshot is our last line of defence." |
| 2:00 | Viktor | `docker compose ps` and `docker network ls \| grep phoenix` | "12 containers on 4 networks. The database network is internal: no route to the internet, invisible from the host." |
| 3:00 | Boris | Grafana: all services UP | "Prometheus probes every service from outside every 5 seconds." |
| 3:30 | Boris | `./chaos/chaos.sh crash` | "We kill the API process. Watch the right terminal." (wait ~15 s) "Detected in about 8 s (two failed probes, 5 s apart), diagnosed as a crash, started, verified healthy 3 times in a row about 6 s later, report written." (measured: 8.3 s / 6.5 s, docs/RESULTS.md) |
| 4:30 | Bogdan | `./chaos/chaos.sh oom` | "A memory leak. Plain Docker would just restart it and it would die again. Phoenix reads `OOMKilled=true`, raises the limit by 50% (up to a ceiling) and flags it for a developer." |
| 5:30 | Bogdan | `ls -t reports/*.md \| head -1 \| xargs cat` | "Every incident gets a blameless post-mortem: timeline, evidence, MTTD, MTTR." |
| 6:15 | Bogdan | `./chaos/chaos.sh drift` | "Someone edits the live web config by hand. Nothing is broken *yet*: NGINX only reads it on restart. Phoenix hashes the file, sees drift and restores the baseline **before** it causes an outage." |
| 7:15 | Boris | `./chaos/chaos.sh db-stop` | "The database stops. The API fails too, but it is a victim. Phoenix fixes the root cause and links the two incidents; Alertmanager suppresses the duplicate page." |
| 8:15 | Jana | `./k8s/phoenix-k8s.sh kill-pod` then `./k8s/phoenix-k8s.sh bad-release` | "Kubernetes gives the same loop natively: the ReplicaSet replaces a deleted pod; a broken release stalls because `maxUnavailable: 0`, the old pods keep serving, and `rollout undo` brings v1 back." |
| 10:00 | Jana | `cat security/results/hardening-*.txt \| head` | "Least privilege: non-root, read-only root filesystem, all capabilities dropped. The responder only reaches Docker through a filtering socket proxy." |
| 10:45 | Bogdan | `./scripts/verify.sh` | "After all of that, every layer is green again: containers, networks, config, a real order through the whole stack, monitoring." |
| 11:30 | All | Final slide | Results table + LLM disclosure slide, then questions. |

## Likely questions (and short answers)

- **Why not let Docker restart everything?** Docker only restarts on *exit*. It cannot see
  a hang, a paused container, a network split or config drift, and blind restarts hide
  the reason (OOM) and loop forever. The responder diagnoses first and escalates.
- **Why both Prometheus and a watchdog?** Defence in depth: if monitoring is down,
  the watchdog still detects; whichever fires first opens the incident, the other is de-duplicated.
- **Isn't giving the responder Docker access dangerous?** Yes, it is effectively root on
  the host. That is why it uses a socket proxy, runs non-root with a read-only filesystem,
  and its code has a bounded set of actions (no exec, it only re-creates containers from
  their own recorded spec). Honest limit: the proxy allows container create + POST, so a
  compromised responder could still start a privileged container. The proxy removes
  everything else (exec, swarm, secrets, volumes, plugins...) and the responder has no shell tools.
- **What if the responder itself crashes?** `restart: unless-stopped` + Prometheus
  alert `ResponderDown`. Kubernetes and the VM snapshot remain as independent tiers.
- **VM vs containers here?** The VM gives hardware-level isolation and whole-machine
  snapshots (Tier 3); containers give fast, fine-grained recovery (seconds, not minutes).
