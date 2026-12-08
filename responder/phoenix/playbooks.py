"""Recovery playbooks.

Each root cause maps to an escalation ladder: attempt 1 runs the least
invasive fix, attempt 2 a stronger one, and after the last rung the incident
is escalated to a human (with the Tier-3 suggestion: restore the VM snapshot).

  cause              attempt 1                 attempt 2
  -----------------  ------------------------  --------------------------
  container_missing  recreate from baseline    recreate from baseline
  container_paused   unpause                   restart
  container_oom      raise mem limit +restart  recreate from baseline
  config_drift       restore config + restart  recreate from baseline
  crash_loop         restart                   recreate from baseline
  container_crashed  start                     recreate from baseline
  container_stopped  start                     recreate from baseline
  network_detached   reconnect network         restart
  dependency_down    (handled on the dependency itself)
  unresponsive       restart                   recreate from baseline
  disk_pressure      prune dangling images     (escalate)
  vm_stopped         virsh start               revert to snapshot
  vm_paused          virsh resume              virsh reset
  vm_unresponsive    virsh reset               revert to snapshot
  vm_missing         (escalate: a human must create it)
"""
from __future__ import annotations

import shutil

from .config import ServiceSpec
from .models import Cause, Diagnosis

LADDER = {
    Cause.CONTAINER_MISSING: ["recreate", "recreate"],
    Cause.CONTAINER_PAUSED: ["unpause", "restart"],
    Cause.CONTAINER_OOM: ["raise_memory_and_restart", "recreate"],
    Cause.CONFIG_DRIFT: ["restore_config_and_restart", "recreate"],
    Cause.CRASH_LOOP: ["restart", "recreate"],
    Cause.CONTAINER_CRASHED: ["start", "recreate"],
    Cause.CONTAINER_STOPPED: ["start", "recreate"],
    Cause.NETWORK_DETACHED: ["reconnect_networks", "restart"],
    Cause.UNRESPONSIVE: ["restart", "recreate"],
    Cause.DISK_PRESSURE: ["prune_images"],
    Cause.VM_STOPPED: ["vm_start", "vm_revert"],
    Cause.VM_PAUSED: ["vm_resume", "vm_reset"],
    Cause.VM_UNRESPONSIVE: ["vm_reset", "vm_revert"],
    Cause.VM_MISSING: [],
    Cause.UNKNOWN: ["restart", "recreate"],
}


def plan(cause: Cause, attempt: int) -> str | None:
    """Return the playbook step for a 1-based attempt number, or None = escalate."""
    steps = LADDER.get(cause, LADDER[Cause.UNKNOWN])
    return steps[attempt - 1] if attempt <= len(steps) else None


def execute(step: str, spec: ServiceSpec, diag: Diagnosis, docker, vm=None) -> str:
    if step == "prune_images":          # host-level step: no container involved
        return docker.prune_images()
    if step.startswith("vm_"):
        d = spec.domain
        if step == "vm_start":
            return vm.start(d)
        if step == "vm_resume":
            return vm.resume(d)
        if step == "vm_reset":
            return vm.reset(d)
        if step == "vm_revert":
            if not spec.snapshot:
                raise RuntimeError("no snapshot configured for this VM")
            return vm.revert(d, spec.snapshot)
    c = spec.container
    if step == "start":
        st = docker.state(c)
        return docker.start(c) if st.status != "running" else docker.restart(c)
    if step == "restart":
        # A hung process will not shut down gracefully: do not wait the default
        # 10 s for SIGTERM before Docker sends SIGKILL (e2e test S3 finding).
        return docker.restart(c, timeout=2 if diag.cause == Cause.UNRESPONSIVE else 10)
    if step == "unpause":
        return docker.unpause(c)
    if step == "recreate":
        return docker.recreate(c)
    if step == "reconnect_networks":
        done = [docker.reconnect(c, n, [spec.name]) for n in diag.evidence.get("missing_networks", spec.networks)]
        return "; ".join(done) or "nothing to reconnect"
    if step == "raise_memory_and_restart":
        current = diag.evidence.get("memory_limit") or docker.state(c).memory_limit
        ceiling = spec.max_memory_mb * 1024 * 1024
        msg = "no memory limit set"
        if current:
            new = min(int(current * 1.5), ceiling)
            msg = docker.set_memory(c, new) if new > current else f"limit already at ceiling {spec.max_memory_mb} MiB"
        return f"{msg}; {docker.start(c) if docker.state(c).status != 'running' else docker.restart(c)}"
    if step == "restore_config_and_restart":
        shutil.copyfile(spec.config_baseline, spec.config_managed)
        return f"restored {spec.config_managed} from baseline; {docker.restart(c)}"
    raise ValueError(f"unknown playbook step {step}")
