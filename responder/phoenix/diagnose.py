"""Diagnosis: turn raw signals into a root cause.

The order of the checks matters. We go from "is the container even there?"
down to "is something it depends on broken?", so the most specific and
cheapest-to-confirm explanation wins:

  1. missing            -> CONTAINER_MISSING
  2. paused             -> CONTAINER_PAUSED
  3. OOMKilled          -> CONTAINER_OOM
  4. config drift       -> CONFIG_DRIFT   (checked before crash: drift explains crashes)
  5. restart loop       -> CRASH_LOOP
  6. exited (code 0/!0) -> CONTAINER_STOPPED / CONTAINER_CRASHED
  7. missing network    -> NETWORK_DETACHED
  8. dependency down    -> DEPENDENCY_DOWN (target = the dependency)
  9. probe passes now   -> TRANSIENT (healthy again: nothing to fix)
 10. otherwise          -> UNRESPONSIVE (running, but not answering)

Virtual machines (kind: vm) have their own, shorter list: missing, stopped,
paused, healthy again (transient), unresponsive. See diagnose_vm().
"""
from __future__ import annotations

import hashlib
import shutil

from .config import ServiceSpec, Settings
from .models import Cause, Diagnosis
from .probes import probe


def sha256(path: str) -> str | None:
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def config_drift(spec: ServiceSpec) -> dict | None:
    if not (spec.config_managed and spec.config_baseline):
        return None
    running, baseline = sha256(spec.config_managed), sha256(spec.config_baseline)
    if baseline and running != baseline:
        return {"managed": spec.config_managed, "running_sha256": running, "baseline_sha256": baseline}
    return None


def diagnose_vm(spec: ServiceSpec, vm, probe_fn) -> Diagnosis:
    st = vm.state(spec.domain)
    ev = {"domain": spec.domain, "status": st.status}
    if not st.exists:
        return Diagnosis(Cause.VM_MISSING, f"VM {spec.domain} does not exist (create it: ./vm/phoenix-vm.sh create)",
                         spec.name, ev)
    if st.status in ("shut off", "crashed", "shutdown"):
        return Diagnosis(Cause.VM_STOPPED, f"VM {spec.domain} is {st.status}", spec.name, ev)
    if st.status in ("paused", "pmsuspended"):
        return Diagnosis(Cause.VM_PAUSED, f"VM {spec.domain} is paused (frozen)", spec.name, ev)
    res = probe_fn(spec.probe)
    if res.ok:
        return Diagnosis(Cause.TRANSIENT, f"VM {spec.domain} is healthy again ({res.detail}); no action needed",
                         spec.name, {**ev, "probe": res.detail})
    return Diagnosis(Cause.VM_UNRESPONSIVE, f"VM {spec.domain} is {st.status} but the guest does not answer "
                     f"({res.detail})", spec.name, {**ev, "probe": res.detail})


def diagnose(spec: ServiceSpec, settings: Settings, docker, probe_fn=probe, vm=None) -> Diagnosis:
    if spec.kind == "vm":
        return diagnose_vm(spec, vm, probe_fn)
    st = docker.state(spec.container)
    ev = {
        "container": spec.container,
        "status": st.status,
        "exit_code": st.exit_code,
        "oom_killed": st.oom_killed,
        "health": st.health,
        "restart_count": st.restart_count,
        "networks": st.networks,
        "log_tail": st.log_tail[-800:],
    }

    if not st.exists:
        return Diagnosis(Cause.CONTAINER_MISSING, f"{spec.container} does not exist", spec.name, ev)
    if st.status == "paused":
        return Diagnosis(Cause.CONTAINER_PAUSED, f"{spec.container} is paused", spec.name, ev)
    if st.oom_killed:
        return Diagnosis(Cause.CONTAINER_OOM,
                         f"{spec.container} was killed by the OOM killer (limit {st.memory_limit // 2**20} MiB)",
                         spec.name, {**ev, "memory_limit": st.memory_limit})

    drift = config_drift(spec)
    if drift:
        return Diagnosis(Cause.CONFIG_DRIFT, f"running config of {spec.name} differs from baseline",
                         spec.name, {**ev, **drift})

    if st.status == "restarting":
        return Diagnosis(Cause.CRASH_LOOP, f"{spec.container} is crash-looping ({st.restart_count} restarts)",
                         spec.name, ev)
    if st.status in ("exited", "dead", "created"):
        if st.exit_code == 0:
            return Diagnosis(Cause.CONTAINER_STOPPED, f"{spec.container} was stopped (exit 0)", spec.name, ev)
        return Diagnosis(Cause.CONTAINER_CRASHED, f"{spec.container} crashed (exit {st.exit_code})", spec.name, ev)

    missing = [n for n in spec.networks if n not in st.networks]
    if missing:
        return Diagnosis(Cause.NETWORK_DETACHED, f"{spec.container} is not attached to {', '.join(missing)}",
                         spec.name, {**ev, "missing_networks": missing})

    for dep in spec.depends_on:
        dspec = settings.services.get(dep)
        if dspec is None:
            continue
        if dspec.kind == "vm":
            continue                    # containers never depend on the VM at runtime
        res = probe_fn(dspec.probe)
        if not res.ok:
            return Diagnosis(Cause.DEPENDENCY_DOWN, f"{spec.name} is failing because dependency {dep} is down "
                             f"({res.detail})", dep, {**ev, "dependency": dep, "dependency_probe": res.detail})

    res = probe_fn(spec.probe)
    if res.ok:
        # The failure is over (e.g. a late Alertmanager alert after the watchdog
        # already fixed it, or a container that was still starting). Restarting a
        # healthy service would cause the outage we are trying to prevent.
        return Diagnosis(Cause.TRANSIENT, f"{spec.container} is healthy again ({res.detail}); no action needed",
                         spec.name, {**ev, "probe": res.detail})
    return Diagnosis(Cause.UNRESPONSIVE, f"{spec.container} is running but not answering ({res.detail})",
                     spec.name, {**ev, "probe": res.detail})


def disk_usage(path: str) -> float:
    """Used fraction of the filesystem holding *path* (0.0 - 1.0).

    shutil.disk_usage works on Linux, macOS and Windows (os.statvfs is POSIX-only).
    "free" is the space available to unprivileged users, like df's "Avail".
    """
    du = shutil.disk_usage(path)
    return 0.0 if du.total == 0 else 1 - du.free / du.total
