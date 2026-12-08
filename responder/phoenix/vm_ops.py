"""KVM virtual machines through libvirt (the `virsh` command line tool).

The responder container gets the host's libvirt socket mounted
(/var/run/libvirt) and runs `virsh -c qemu:///system ...`. Everything the
responder does to a VM goes through this class:

  state       virsh domstate            is it running / paused / shut off?
  ping        virsh qemu-agent-command   does the guest OS still answer?
  start       virsh start                boot a stopped VM
  resume      virsh resume               un-freeze a paused VM
  reset       virsh reset                hard reset (like the reset button)
  revert      virsh snapshot-revert      go back to the known-good snapshot
  destroy     virsh destroy              pull the plug (chaos button only)
  suspend     virsh suspend              freeze the VM (chaos button only)
  stats       virsh domstats             CPU and memory for the Control Room

Health is checked with the QEMU guest agent (a small service inside the VM)
through libvirt, not over the network: it works even when Docker's and
libvirt's firewall rules would block container -> VM traffic.

If libvirt is not reachable (e.g. a laptop without KVM), available() is False
and the responder simply skips VM services.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import time
from dataclasses import dataclass

from .models import ProbeResult

log = logging.getLogger("phoenix.vm")
URI = "qemu:///system"


@dataclass
class VMState:
    exists: bool
    status: str = "missing"    # running | paused | shut off | crashed | missing | unknown


class VirshOps:
    def __init__(self, uri: str = URI, runner=None):
        self.uri = uri
        self._run = runner or self._subprocess
        self._available: bool | None = None
        self._checked_at = 0.0
        self._last_cpu: dict[str, tuple[float, float]] = {}   # domain -> (cpu_time_ns, wall_time)

    # ------------------------------------------------------------ plumbing
    def _subprocess(self, args: list[str], timeout: float) -> tuple[int, str]:
        try:
            p = subprocess.run(["virsh", "-c", self.uri, *args], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "virsh timed out"
        return p.returncode, (p.stdout if p.returncode == 0 else p.stderr).strip()

    def virsh(self, *args: str, timeout: float = 15) -> str:
        rc, out = self._run(list(args), timeout)
        if rc != 0:
            raise RuntimeError(f"virsh {' '.join(args)}: {out}")
        return out

    def available(self) -> bool:
        """Is libvirt reachable? Re-checked at most every 30 s."""
        if self._available is not None and time.time() - self._checked_at < 30:
            return self._available
        self._checked_at = time.time()
        if self._run is self._subprocess and shutil.which("virsh") is None:
            self._available = False
        else:
            rc, out = self._run(["uri"], 5)
            self._available = rc == 0
            if rc != 0:
                log.info("libvirt not reachable, VM services skipped: %s", out)
        return self._available

    # ------------------------------------------------------------ inspection
    def state(self, domain: str) -> VMState:
        rc, out = self._run(["domstate", domain], 10)
        if rc != 0:
            if "failed to get domain" in out.lower() or "domain not found" in out.lower():
                return VMState(False)
            return VMState(True, "unknown")
        return VMState(True, out.splitlines()[0].strip())

    def ping(self, domain: str, timeout: int = 3) -> ProbeResult:
        """Guest agent ping: proves the guest OS is alive, not just the QEMU process."""
        t0 = time.perf_counter()
        rc, out = self._run(["qemu-agent-command", domain, '{"execute":"guest-ping"}', "--timeout", str(timeout)],
                            timeout + 5)
        ms = (time.perf_counter() - t0) * 1000
        if rc == 0:
            return ProbeResult(True, "guest agent answered", ms)
        return ProbeResult(False, f"guest agent: {out.splitlines()[0] if out else 'no answer'}", ms)

    def stats(self, domain: str) -> dict:
        """CPU % (of the VM's vCPUs) and memory, parsed from virsh domstats."""
        rc, out = self._run(["domstats", domain, "--state", "--cpu-total", "--balloon", "--vcpu"], 10)
        if rc != 0:
            return {}
        kv = {}
        for line in out.splitlines():
            if "=" in line:
                k, v = line.strip().split("=", 1)
                kv[k] = v
        res = {"vcpus": int(kv.get("vcpu.current", 0) or 0)}
        if "balloon.current" in kv:
            total_kib = int(kv["balloon.current"])
            unused_kib = int(kv.get("balloon.unused", 0) or 0)
            res["mem_total_mb"] = round(total_kib / 1024)
            res["mem_used_mb"] = round((total_kib - unused_kib) / 1024) if unused_kib else None
        if "cpu.time" in kv:
            now, cpu_ns = time.time(), float(kv["cpu.time"])
            prev = self._last_cpu.get(domain)
            self._last_cpu[domain] = (cpu_ns, now)
            if prev and now > prev[1] and res["vcpus"]:
                pct = (cpu_ns - prev[0]) / 1e9 / (now - prev[1]) / res["vcpus"] * 100
                res["cpu_pct"] = round(max(0.0, min(pct, 100.0)), 1)
        return res

    def snapshots(self, domain: str) -> list[str]:
        rc, out = self._run(["snapshot-list", domain, "--name"], 10)
        return [s for s in out.splitlines() if s.strip()] if rc == 0 else []

    # ------------------------------------------------------------ actions
    def start(self, domain: str) -> str:
        self.virsh("start", domain)
        return "VM started"

    def resume(self, domain: str) -> str:
        self.virsh("resume", domain)
        return "VM resumed"

    def reset(self, domain: str) -> str:
        self.virsh("reset", domain)
        return "VM hard-reset"

    def revert(self, domain: str, snapshot: str) -> str:
        self.virsh("snapshot-revert", domain, snapshot, "--running", timeout=120)
        return f"VM reverted to snapshot '{snapshot}'"

    def destroy(self, domain: str) -> str:
        self.virsh("destroy", domain)
        return "VM powered off (plug pulled)"

    def suspend(self, domain: str) -> str:
        self.virsh("suspend", domain)
        return "VM frozen"

