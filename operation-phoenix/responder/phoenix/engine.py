"""The closed loop: detect -> diagnose -> recover -> verify -> report.

The watchdog thread probes every service (containers over HTTP/TCP, the
KVM backup VM through its guest agent) every 2 seconds. A failure opens an
incident; only one incident per service can be active at a time.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

import requests
from prometheus_client import Counter, Gauge, Histogram

from . import playbooks, report
from .config import Settings
from .diagnose import config_drift, diagnose, disk_usage
from .models import Action, Cause, Diagnosis, Incident, ProbeResult, State
from .probes import probe

log = logging.getLogger("phoenix.engine")

INCIDENTS = Counter("phoenix_incidents_total", "Incidents opened", ["service", "cause", "source"])
OUTCOMES = Counter("phoenix_incident_outcomes_total", "Incident outcomes", ["service", "outcome"])
ACTIONS = Counter("phoenix_recovery_actions_total", "Recovery actions", ["service", "action", "result"])
ACTIVE = Gauge("phoenix_active_incidents", "Incidents currently being handled")
UP = Gauge("phoenix_service_up", "Responder probe result (1 = healthy)", ["service"])
MTTR = Histogram("phoenix_recovery_seconds", "Detection to verified recovery",
                 ["service"], buckets=(2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 300))
MTTD = Histogram("phoenix_detection_seconds", "First failure to detection",
                 ["service"], buckets=(1, 2, 5, 10, 15, 20, 30, 60))


class Engine:
    def __init__(self, settings: Settings, docker, probe_fn=probe, sleep=time.sleep, vm=None):
        self.s = settings
        self.docker = docker
        self.vm = vm                      # VirshOps (KVM/libvirt) or None
        self._raw_probe = probe_fn
        self.probe = self._probe
        self.sleep = sleep
        self.active: dict[str, Incident] = {}
        self.history: deque[Incident] = deque(maxlen=200)
        self.fail_streak: dict[str, int] = defaultdict(int)
        self.first_fail: dict[str, float] = {}
        self.recent: dict[str, deque] = defaultdict(lambda: deque(maxlen=20))
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self.started = time.time()
        self.last_tick = self.started          # watchdog liveness, exposed by GET /health
        self._baselined = False
        self.seen_healthy: set[str] = set()
        self.last_probe: dict[str, ProbeResult] = {}   # latest watchdog result, for the Control Room
        self.quiet_until: dict[str, float] = {}         # after an escalation: a human has it, stop re-opening

    def _probe(self, spec_probe: dict) -> ProbeResult:
        """HTTP/TCP probes for containers; guest-agent ping (through libvirt) for VMs."""
        if spec_probe.get("type") == "vm-agent":
            if self.vm is None:
                return ProbeResult(False, "libvirt not available")
            return self.vm.ping(spec_probe["domain"], int(spec_probe.get("timeout", 3)))
        return self._raw_probe(spec_probe)

    def vm_watchable(self, spec) -> bool:
        """A VM is only watched if libvirt is reachable and the VM has been created."""
        return self.vm is not None and self.vm.available() and self.vm.state(spec.domain).exists

    # ---------------------------------------------------------------- intake
    def open_incident(self, service: str, source: str, first_seen: float | None = None,
                      hint: Cause | None = None, background: bool = True) -> Incident | None:
        if service != "host" and service not in self.s.services:
            log.warning("ignoring signal for unknown service %s", service)
            return None
        with self.lock:
            if service in self.active:
                self.active[service].log(f"duplicate signal from {source} (already handling)")
                return None
            now = time.time()
            inc = Incident(
                id=f"INC-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{service}",
                service=service, source=source, first_seen=first_seen or now, detected_at=now,
            )
            inc.latent = source in ("watchdog:drift", "watchdog:topology")
            inc.log(f"incident opened by {source}" + (" (latent fault, no outage yet)" if inc.latent else ""))
            self.active[service] = inc
            ACTIVE.set(len({id(v) for v in self.active.values()}))
        if background:
            threading.Thread(target=self._run, args=(inc, hint), daemon=True, name=inc.id).start()
        else:
            self._run(inc, hint)
        return inc

    # ---------------------------------------------------------------- loop
    def _run(self, inc: Incident, hint: Cause | None) -> None:
        try:
            self._handle(inc, hint)
        except Exception as exc:  # noqa: BLE001 - the responder must never die mid-incident
            log.exception("incident %s failed", inc.id)
            inc.notes.append(f"responder error: {exc!r}")
            inc.set_state(State.ESCALATED)
        finally:
            self._close(inc)

    def _handle(self, inc: Incident, hint: Cause | None) -> None:
        # 1. DIAGNOSE --------------------------------------------------------
        inc.set_state(State.DIAGNOSING)
        if inc.service == "host" or hint == Cause.DISK_PRESSURE:
            used = disk_usage(self.s.disk_path)
            inc.diagnosis = Diagnosis(Cause.DISK_PRESSURE, f"disk {self.s.disk_path} is {used:.0%} full",
                                      "host", {"used_ratio": round(used, 3)})
        else:
            inc.diagnosis = diagnose(self.s.services[inc.service], self.s, self.docker, self.probe, vm=self.vm)
        d = inc.diagnosis
        INCIDENTS.labels(inc.service, d.cause.value, inc.source).inc()
        MTTD.labels(inc.service).observe(inc.mttd)
        inc.log(f"diagnosis: {d.cause.value} - {d.summary}")

        # Healthy again before we touched it: verify, act only if it fails again.
        if d.cause == Cause.TRANSIENT:
            if self._verify(inc, inc.service):
                inc.notes.append("service was healthy again when diagnosed; no recovery action taken")
                inc.verified_at = time.time()
                inc.set_state(State.RESOLVED)
                return
            d = diagnose(self.s.services[inc.service], self.s, self.docker, self.probe, vm=self.vm)
            if d.cause == Cause.TRANSIENT:      # flapping between ok and failing: treat as a hang
                d = Diagnosis(Cause.UNRESPONSIVE, f"{inc.service} keeps failing verification", inc.service,
                              d.evidence)
            inc.notes.append(f"failed again during verification: {d.cause.value} - {d.summary}")
            inc.log(f"re-diagnosis: {d.cause.value}")

        # A dependency is the real culprit: fix it first, then re-check us.
        if d.cause == Cause.DEPENDENCY_DOWN:
            dep = d.target
            with self.lock:
                other = self.active.get(dep)
                if other is None:
                    # Claim the dependency so the watchdog does not open a
                    # second incident that would act on the same container.
                    self.active[dep] = inc
            if other is not None:
                # Correlation: the dependency already has its own incident. Do not
                # act on the same container twice; wait for that incident instead.
                inc.notes.append(f"correlated with {other.id} (root cause on '{dep}')")
                inc.log(f"waiting for correlated incident {other.id}")
                deadline = time.time() + self.s.verify_timeout * 2
                while dep in self.active and time.time() < deadline:
                    self.sleep(1)
            else:
                inc.notes.append(f"root cause is upstream dependency '{dep}'; recovering it first")
                dep_diag = diagnose(self.s.services[dep], self.s, self.docker, self.probe, vm=self.vm)
                inc.log(f"dependency diagnosis: {dep_diag.cause.value} - {dep_diag.summary}")
                if not self._recover(inc, dep, dep_diag):
                    return
            # After the dependency is back, the original service may already be fine.
            if self._verify(inc, inc.service, quick=True):
                inc.verified_at = time.time()
                inc.set_state(State.RESOLVED)
                return
            # Keep the dependency as the recorded root cause; fix what is left.
            d = diagnose(self.s.services[inc.service], self.s, self.docker, self.probe, vm=self.vm)
            inc.notes.append(f"still failing after dependency fix: {d.cause.value} - {d.summary}")
            inc.log(f"re-diagnosis after dependency fix: {d.cause.value}")

        self._recover(inc, d.target, d)

    def _recover(self, inc: Incident, service: str, diag: Diagnosis) -> bool:
        """Walk the escalation ladder for one service. Returns True if verified."""
        spec = self.s.services.get(service)
        attempt = 0
        while True:
            attempt += 1
            inc.attempts += 1
            step = playbooks.plan(diag.cause, attempt)
            if step is None or inc.attempts > self.s.max_attempts:
                self._escalate(inc, f"automatic recovery of {service} exhausted after {attempt - 1} attempt(s)")
                return False
            # 2. RECOVER -----------------------------------------------------
            inc.set_state(State.RECOVERING)
            try:
                detail = playbooks.execute(step, spec, diag, self.docker, vm=self.vm)
                inc.actions.append(Action(f"{service}:{step}", True, detail))
                ACTIONS.labels(service, step, "ok").inc()
                inc.log(f"action {step} on {service}: {detail}")
            except Exception as exc:  # noqa: BLE001
                inc.actions.append(Action(f"{service}:{step}", False, repr(exc)))
                ACTIONS.labels(service, step, "failed").inc()
                inc.log(f"action {step} on {service} FAILED: {exc!r}")
                continue
            inc.recovered_at = time.time()
            if diag.cause == Cause.DISK_PRESSURE:
                used = disk_usage(self.s.disk_path)
                ok = used < self.s.disk_threshold
                inc.verification.append({"t": time.time(), "service": "host", "ok": ok,
                                         "detail": f"disk {used:.0%} used"})
                if ok:
                    inc.verified_at = time.time()
                    inc.set_state(State.RESOLVED)
                    return True
                continue
            # 3. VERIFY ------------------------------------------------------
            if self._verify(inc, service) and self._verify_dependents(inc, service):
                inc.verified_at = time.time()
                inc.set_state(State.RESOLVED)
                return True
            inc.log(f"verification failed after {step}; escalating to next rung")

    def _verify(self, inc: Incident, service: str, quick: bool = False) -> bool:
        """N consecutive successful probes within the timeout window."""
        inc.set_state(State.VERIFYING)
        spec = self.s.services[service]
        need = 1 if quick else self.s.verify_successes
        deadline = time.time() + (self.s.verify_interval * 3 if quick else self.s.verify_timeout)
        streak = checks = 0
        while time.time() < deadline or checks < need:
            checks += 1
            r = self.probe(spec.probe)
            if spec.kind == "vm":
                vst = self.vm.state(spec.domain)
                ok = r.ok and vst.status == "running"
                detail = f"{r.detail}, VM {vst.status}"
            else:
                st = self.docker.state(spec.container, log_lines=0)
                ok = r.ok and st.status == "running" and st.health != "unhealthy"
                detail = f"{r.detail}, container {st.status}/{st.health or 'no-healthcheck'}"
            inc.verification.append({"t": time.time(), "service": service, "ok": ok, "detail": detail})
            streak = streak + 1 if ok else 0
            if streak >= need:
                return True
            self.sleep(self.s.verify_interval)
        return False

    def _verify_dependents(self, inc: Incident, service: str) -> bool:
        """End-to-end check: services that depend on the recovered one must be healthy too."""
        for name, spec in self.s.services.items():
            if service in spec.depends_on:
                r = self.probe(spec.probe)
                inc.verification.append({"t": time.time(), "service": name, "ok": r.ok,
                                         "detail": f"dependent check: {r.detail}"})
        return True  # dependents are informational; they get their own incident if still broken

    def _escalate(self, inc: Incident, reason: str) -> None:
        inc.set_state(State.ESCALATED)
        inc.notes.append(reason)
        inc.notes.append("Manual fallback: './phoenix.sh up' rebuilds the containers; "
                         "'vm/phoenix-vm.sh revert' restores the backup VM; "
                         "'backup/restore.sh' restores the database from the latest backup.")
        self._notify(f"[Operation Phoenix] ESCALATION {inc.id}: {reason}")

    def _notify(self, text: str) -> None:
        log.warning(text)
        if self.s.notify_webhook:
            try:
                requests.post(self.s.notify_webhook, json={"text": text}, timeout=5)
            except requests.RequestException:
                log.exception("notification webhook failed")

    def _close(self, inc: Incident) -> None:
        with self.lock:
            for svc in [k for k, v in self.active.items() if v is inc]:
                self.active.pop(svc)
                self.fail_streak[svc] = 0
                self.first_fail.pop(svc, None)
            ACTIVE.set(len({id(v) for v in self.active.values()}))
            self.history.appendleft(inc)
            self.recent[inc.service].append(time.time())
        OUTCOMES.labels(inc.service, inc.state.value).inc()
        if inc.mttr is not None:
            MTTR.labels(inc.service).observe(inc.mttr)
        window = [t for t in self.recent[inc.service] if time.time() - t < self.s.flap_window]
        if len(window) >= self.s.flap_limit:
            note = (f"FLAPPING: {len(window)} incidents for {inc.service} within "
                    f"{int(self.s.flap_window)} s. Automatic recovery masks a recurring fault; needs a human.")
            inc.notes.append(note)
            self._notify(f"[Operation Phoenix] {note}")
        if inc.state == State.ESCALATED:
            # Without this the watchdog would open the same incident again every
            # interval (found when the dev machine's disk really was 97% full).
            self.quiet_until[inc.service] = time.time() + self.s.escalation_quiet
        if inc.state == State.RESOLVED:
            self.baseline_all()  # refresh known-good specs (e.g. a raised memory limit)
        try:
            paths = report.write(inc, self.s.reports_dir)
        except OSError as exc:
            # e.g. reports/ not writable by the responder's user (wrong owner).
            # The incident is still available from GET /incidents.
            log.error("incident %s %s: could not write report to %s: %s",
                      inc.id, inc.state.value, self.s.reports_dir, exc)
            return
        log.info("incident %s %s (mttr=%s) report=%s", inc.id, inc.state.value, inc.mttr, paths[1])

    # ---------------------------------------------------------------- watchdog
    def baseline_all(self) -> None:
        for spec in self.s.services.values():
            if spec.kind == "container" and self.docker.state(spec.container, 0).status == "running":
                self.docker.capture_baseline(spec.container)

    def tick(self) -> None:
        """One watchdog pass over every service."""
        for name, spec in self.s.services.items():
            if name in self.active:
                continue
            if spec.kind == "vm" and not self.vm_watchable(spec):
                UP.labels(name).set(0)
                self.last_probe[name] = ProbeResult(False, "unavailable")
                continue                # no libvirt here, or the VM was not created yet
            r = self.probe(spec.probe)
            self.last_probe[name] = r
            UP.labels(name).set(1 if r.ok else 0)
            if not r.ok and name not in self.seen_healthy and time.time() - self.started < self.s.startup_grace:
                continue                # still booting (e.g. web waits for api): not an incident
            if r.ok:
                self.seen_healthy.add(name)
                self.fail_streak[name] = 0
                self.first_fail.pop(name, None)
                if config_drift(spec):  # latent fault: config changed but not yet loaded
                    self.open_incident(name, "watchdog:drift", hint=Cause.CONFIG_DRIFT)
                    continue
                if spec.kind == "vm":
                    continue
                if spec.networks:       # latent fault: topology drift (e2e test S6 finding)
                    attached = self.docker.state(spec.container, log_lines=0).networks
                    if any(n not in attached for n in spec.networks):
                        self.open_incident(name, "watchdog:topology", hint=Cause.NETWORK_DETACHED)
                        continue
                if name not in self.docker.baselines:
                    self.docker.capture_baseline(spec.container)
                continue
            self.first_fail.setdefault(name, time.time())
            self.fail_streak[name] += 1
            if self.fail_streak[name] >= self.s.failure_threshold and not self._quiet(name):
                self.open_incident(name, "watchdog", first_seen=self.first_fail[name])
        if (disk_usage(self.s.disk_path) >= self.s.disk_threshold and "host" not in self.active
                and not self._quiet("host")):
            self.open_incident("host", "watchdog", hint=Cause.DISK_PRESSURE)

    def _quiet(self, service: str) -> bool:
        """True while a recently escalated service is left to the human."""
        return time.time() < self.quiet_until.get(service, 0)

    def run_forever(self) -> None:
        # Nothing in here may escape: if this thread dies, detection stops while
        # the HTTP API still looks alive. Typical cause: the socket proxy is not
        # accepting connections yet right after a reboot / "compose restart".
        while not self._stop.is_set():
            try:
                if not self._baselined:
                    self.baseline_all()
                    self._baselined = True
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("watchdog pass failed; retrying in %ss", self.s.watch_interval)
            self.last_tick = time.time()
            self._stop.wait(self.s.watch_interval)

    def watchdog_alive(self) -> bool:
        """False if the watchdog loop has not completed a pass for 3 intervals (min 30 s)."""
        return time.time() - self.last_tick < max(30.0, 3 * self.s.watch_interval)

    def stop(self) -> None:
        self._stop.set()
