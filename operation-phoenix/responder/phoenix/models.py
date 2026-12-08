"""Data types shared by the responder modules."""
from __future__ import annotations

import enum
import time
from dataclasses import asdict, dataclass, field
from typing import Optional


class Cause(str, enum.Enum):
    """Root-cause classes the diagnoser can assign to an incident."""
    CONTAINER_MISSING = "container_missing"      # container removed / never created
    CONTAINER_CRASHED = "container_crashed"      # exited with non-zero code
    CONTAINER_STOPPED = "container_stopped"      # exited with code 0 (stopped by someone)
    CONTAINER_OOM = "container_oom"              # killed by the kernel OOM killer
    CONTAINER_PAUSED = "container_paused"        # cgroup freezer: paused
    CRASH_LOOP = "crash_loop"                    # keeps restarting
    CONFIG_DRIFT = "config_drift"                # managed config differs from baseline
    NETWORK_DETACHED = "network_detached"        # not attached to an expected network
    DEPENDENCY_DOWN = "dependency_down"          # a service it depends on is down
    UNRESPONSIVE = "unresponsive"                # running but probes fail (hang)
    DISK_PRESSURE = "disk_pressure"              # host disk almost full
    VM_MISSING = "vm_missing"                    # libvirt domain does not exist
    VM_STOPPED = "vm_stopped"                    # VM shut off or crashed
    VM_PAUSED = "vm_paused"                      # VM frozen (virsh suspend)
    VM_UNRESPONSIVE = "vm_unresponsive"          # VM running, guest OS not answering
    TRANSIENT = "transient"                      # healthy again before any action was taken
    UNKNOWN = "unknown"


class State(str, enum.Enum):
    """Incident lifecycle: the closed loop."""
    DETECTED = "detected"
    DIAGNOSING = "diagnosing"
    RECOVERING = "recovering"
    VERIFYING = "verifying"
    RESOLVED = "resolved"
    ESCALATED = "escalated"


@dataclass
class ContainerState:
    """Snapshot of what Docker reports about one container."""
    exists: bool
    status: str = "missing"            # running | exited | paused | restarting | created | dead | missing
    exit_code: Optional[int] = None
    oom_killed: bool = False
    health: Optional[str] = None       # healthy | unhealthy | starting | None (no healthcheck)
    restart_count: int = 0
    networks: list = field(default_factory=list)
    memory_limit: int = 0              # bytes, 0 = unlimited
    log_tail: str = ""


@dataclass
class ProbeResult:
    ok: bool
    detail: str
    latency_ms: float = 0.0


@dataclass
class Diagnosis:
    cause: Cause
    summary: str
    target: str                        # the service that must actually be fixed
    evidence: dict = field(default_factory=dict)


@dataclass
class Action:
    name: str
    ok: bool
    detail: str
    at: float = field(default_factory=time.time)


@dataclass
class Incident:
    id: str
    service: str
    source: str                        # watchdog | alertmanager | manual
    first_seen: float                  # first failing signal (probe failure or alert startsAt)
    detected_at: float = field(default_factory=time.time)
    state: State = State.DETECTED
    diagnosis: Optional[Diagnosis] = None
    actions: list = field(default_factory=list)
    attempts: int = 0
    verification: list = field(default_factory=list)
    recovered_at: Optional[float] = None
    verified_at: Optional[float] = None
    notes: list = field(default_factory=list)
    timeline: list = field(default_factory=list)
    latent: bool = False               # found by a drift check before users were affected

    def log(self, message: str) -> None:
        self.timeline.append({"t": time.time(), "event": message})

    def set_state(self, state: State) -> None:
        self.state = state
        self.log(f"state -> {state.value}")

    # Reliability metrics -------------------------------------------------
    @property
    def mttd(self) -> float:
        """Mean time to detect (for this incident): first failure -> detection."""
        return max(0.0, self.detected_at - self.first_seen)

    @property
    def mttr(self) -> Optional[float]:
        """Time to recover: detection -> verified healthy."""
        return None if self.verified_at is None else self.verified_at - self.detected_at

    @property
    def downtime(self) -> Optional[float]:
        if self.verified_at is None:
            return None
        if self.latent:  # no outage before detection; only the controlled restart
            return 0.0
        return self.verified_at - self.first_seen

    def to_dict(self) -> dict:
        d = asdict(self)
        d["state"] = self.state.value
        if self.diagnosis:
            d["diagnosis"]["cause"] = self.diagnosis.cause.value
        d["metrics"] = {
            "mttd_seconds": round(self.mttd, 2),
            "mttr_seconds": None if self.mttr is None else round(self.mttr, 2),
            "downtime_seconds": None if self.downtime is None else round(self.downtime, 2),
        }
        return d
