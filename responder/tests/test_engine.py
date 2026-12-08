"""Unit tests for the Phoenix closed loop, using an in-memory fake Docker."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from phoenix import playbooks  # noqa: E402
from phoenix.config import ServiceSpec, Settings  # noqa: E402
from phoenix.diagnose import diagnose  # noqa: E402
from phoenix.engine import Engine  # noqa: E402
from phoenix.models import Cause, ContainerState, ProbeResult, State  # noqa: E402


class FakeDocker:
    """Simulates container state transitions caused by responder actions."""

    def __init__(self):
        self.c = {}
        self.calls = []
        self.baselines = {}
        self.fail_actions = set()       # action names that raise
        self.ineffective = set()        # action names that "succeed" but fix nothing

    def add(self, name, **kw):
        base = dict(exists=True, status="running", exit_code=0, oom_killed=False, health="healthy",
                    restart_count=0, networks=[], memory_limit=256 * 2**20)
        base.update(kw)
        self.c[name] = ContainerState(**base)

    def state(self, name, log_lines=20):
        return self.c.get(name, ContainerState(exists=False))

    def capture_baseline(self, name):
        self.baselines[name] = True
        return True

    def _act(self, action, name, fix):
        self.calls.append((action, name))
        if action in self.fail_actions:
            raise RuntimeError(f"{action} failed")
        if action not in self.ineffective:
            fix()
        return action

    def _heal(self, name, **extra):
        def f():
            st = self.c.setdefault(name, ContainerState(exists=True))
            st.exists, st.status, st.health, st.oom_killed, st.exit_code = True, "running", "healthy", False, 0
            for k, v in extra.items():
                setattr(st, k, v)
        return f

    def start(self, n): return self._act("start", n, self._heal(n))
    def restart(self, n, timeout=10): return self._act("restart", n, self._heal(n))
    def unpause(self, n): return self._act("unpause", n, self._heal(n))
    def recreate(self, n): return self._act("recreate", n, self._heal(n, networks=["phoenix-frontend", "phoenix-backend"]))
    def prune_images(self): return self._act("prune_images", "-", lambda: None)

    def reconnect(self, n, net, aliases=None):
        return self._act("reconnect", n, lambda: self.c[n].networks.append(net))

    def set_memory(self, n, limit):
        def f():
            self.c[n].memory_limit = limit
        return self._act("set_memory", n, f)


def make(tmp_path, **over):
    services = {
        "web": ServiceSpec("web", "phoenix-web", {"svc": "web"}, depends_on=["api"], networks=["phoenix-frontend"]),
        "api": ServiceSpec("api", "phoenix-api", {"svc": "api"}, depends_on=["db"],
                           networks=["phoenix-frontend", "phoenix-backend"], max_memory_mb=512),
        "db": ServiceSpec("db", "phoenix-db", {"svc": "db"}, networks=["phoenix-backend"]),
    }
    s = Settings(services=services, verify_successes=2, verify_interval=0.0, verify_timeout=0.05,
                 reports_dir=str(tmp_path), disk_path=str(tmp_path), disk_threshold=1.01, startup_grace=0)
    for k, v in over.items():
        setattr(s, k, v)
    d = FakeDocker()
    d.add("phoenix-web", networks=["phoenix-frontend"])
    d.add("phoenix-api", networks=["phoenix-frontend", "phoenix-backend"])
    d.add("phoenix-db", networks=["phoenix-backend"])

    def probe(spec):
        name = {"web": "phoenix-web", "api": "phoenix-api", "db": "phoenix-db"}[spec["svc"]]
        st = d.state(name)
        ok = st.exists and st.status == "running" and st.health != "unhealthy"
        if spec["svc"] == "api" and ok:  # api readiness needs the db
            db = d.state("phoenix-db")
            ok = db.status == "running"
        return ProbeResult(ok, "ok" if ok else "down")

    eng = Engine(s, d, probe_fn=probe, sleep=lambda _x: None)
    return eng, d


def run(eng, service, **kw):
    return eng.open_incident(service, "test", background=False, **kw)


# ----------------------------------------------------------------------- tests
def test_crashed_container_is_started_and_verified(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", status="exited", exit_code=1, networks=["phoenix-frontend", "phoenix-backend"])
    inc = run(eng, "api")
    assert inc.diagnosis.cause == Cause.CONTAINER_CRASHED
    assert inc.state == State.RESOLVED
    assert d.calls[0] == ("start", "phoenix-api")
    assert inc.mttr is not None
    assert (tmp_path / f"{inc.id}.md").exists() and (tmp_path / f"{inc.id}.json").exists()


def test_stopped_container_distinguished_from_crash(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-db", status="exited", exit_code=0, networks=["phoenix-backend"])
    inc = run(eng, "db")
    assert inc.diagnosis.cause == Cause.CONTAINER_STOPPED
    assert inc.state == State.RESOLVED


def test_oom_raises_memory_limit_then_restarts(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", status="exited", exit_code=137, oom_killed=True, memory_limit=256 * 2**20,
          networks=["phoenix-frontend", "phoenix-backend"])
    inc = run(eng, "api")
    assert inc.diagnosis.cause == Cause.CONTAINER_OOM
    assert ("set_memory", "phoenix-api") in d.calls
    assert d.c["phoenix-api"].memory_limit == 384 * 2**20      # 256 * 1.5
    assert inc.state == State.RESOLVED


def test_oom_memory_never_exceeds_ceiling(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", status="exited", exit_code=137, oom_killed=True, memory_limit=500 * 2**20,
          networks=["phoenix-frontend", "phoenix-backend"])
    run(eng, "api")
    assert d.c["phoenix-api"].memory_limit == 512 * 2**20


def test_paused_container_is_unpaused(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-web", status="paused", networks=["phoenix-frontend"])
    inc = run(eng, "web")
    assert inc.diagnosis.cause == Cause.CONTAINER_PAUSED
    assert d.calls == [("unpause", "phoenix-web")]


def test_missing_container_recreated_from_baseline(tmp_path):
    eng, d = make(tmp_path)
    del d.c["phoenix-api"]
    inc = run(eng, "api")
    assert inc.diagnosis.cause == Cause.CONTAINER_MISSING
    assert d.calls[0] == ("recreate", "phoenix-api")
    assert inc.state == State.RESOLVED


def test_network_detached_is_reconnected(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", networks=["phoenix-frontend"], health="healthy")
    inc = run(eng, "api")
    assert inc.diagnosis.cause == Cause.NETWORK_DETACHED
    assert inc.diagnosis.evidence["missing_networks"] == ["phoenix-backend"]
    assert d.calls == [("reconnect", "phoenix-api")]


def test_hang_is_restarted(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", health="unhealthy", networks=["phoenix-frontend", "phoenix-backend"])
    inc = run(eng, "api")
    assert inc.diagnosis.cause == Cause.UNRESPONSIVE
    assert d.calls == [("restart", "phoenix-api")]
    assert inc.state == State.RESOLVED


def test_dependency_is_fixed_instead_of_victim(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-db", status="exited", exit_code=0, networks=["phoenix-backend"])
    inc = run(eng, "api")
    assert inc.diagnosis.cause == Cause.DEPENDENCY_DOWN
    assert inc.diagnosis.target == "db"
    assert ("start", "phoenix-db") in d.calls
    assert ("restart", "phoenix-api") not in d.calls     # the healthy API was left alone
    assert inc.state == State.RESOLVED


def test_ladder_escalates_to_recreate_when_first_fix_fails(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", health="unhealthy", networks=["phoenix-frontend", "phoenix-backend"])
    d.ineffective.add("restart")
    inc = run(eng, "api")
    assert [c[0] for c in d.calls] == ["restart", "recreate"]
    assert inc.state == State.RESOLVED and inc.attempts == 2


def test_escalates_to_human_when_ladder_exhausted(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", health="unhealthy", networks=["phoenix-frontend", "phoenix-backend"])
    d.ineffective.update({"restart", "recreate"})
    inc = run(eng, "api")
    assert inc.state == State.ESCALATED
    assert any("phoenix.sh up" in n for n in inc.notes)


def test_failed_action_moves_to_next_rung(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", status="exited", exit_code=1, networks=["phoenix-frontend", "phoenix-backend"])
    d.fail_actions.add("start")
    inc = run(eng, "api")
    assert not inc.actions[0].ok and inc.actions[1].ok
    assert inc.state == State.RESOLVED


def test_config_drift_restores_baseline(tmp_path):
    eng, d = make(tmp_path)
    base, live = tmp_path / "baseline.conf", tmp_path / "live.conf"
    base.write_text("good config\n")
    live.write_text("broken config {\n")
    spec = eng.s.services["web"]
    spec.config_baseline, spec.config_managed = str(base), str(live)
    d.add("phoenix-web", status="exited", exit_code=1, networks=["phoenix-frontend"])
    inc = run(eng, "web")
    assert inc.diagnosis.cause == Cause.CONFIG_DRIFT
    assert live.read_text() == "good config\n"
    assert ("restart", "phoenix-web") in d.calls


def test_duplicate_signals_are_deduplicated(tmp_path):
    eng, _ = make(tmp_path)
    from phoenix.models import Incident
    eng.active["api"] = Incident(id="x", service="api", source="watchdog", first_seen=0)
    assert eng.open_incident("api", "alertmanager", background=False) is None


def test_unknown_service_ignored(tmp_path):
    eng, _ = make(tmp_path)
    assert eng.open_incident("nope", "test", background=False) is None


def test_watchdog_needs_consecutive_failures(tmp_path):
    eng, d = make(tmp_path, failure_threshold=2)
    eng.open_incident = lambda svc, src, first_seen=None, hint=None, background=True: opened.append(svc)
    opened = []
    d.add("phoenix-web", status="exited", exit_code=1, networks=["phoenix-frontend"])
    eng.tick()
    assert opened == []           # one failed probe is not an incident
    eng.tick()
    assert opened == ["web"]


def test_flapping_is_flagged(tmp_path):
    eng, d = make(tmp_path, flap_limit=3)
    for _ in range(3):
        d.add("phoenix-web", status="exited", exit_code=1, networks=["phoenix-frontend"])
        inc = run(eng, "web")
    assert any("FLAPPING" in n for n in inc.notes)


@pytest.mark.parametrize("cause,attempt,expected", [
    (Cause.CONTAINER_OOM, 1, "raise_memory_and_restart"),
    (Cause.CONTAINER_OOM, 2, "recreate"),
    (Cause.CONTAINER_OOM, 3, None),
    (Cause.DISK_PRESSURE, 2, None),
])
def test_ladder_plan(cause, attempt, expected):
    assert playbooks.plan(cause, attempt) == expected


def test_alertmanager_webhook_opens_incident(tmp_path):
    from phoenix.server import create_app
    eng, d = make(tmp_path)
    opened = []
    eng.open_incident = lambda svc, src, first_seen=None, hint=None, background=True: opened.append((svc, src, first_seen)) or None
    client = create_app(eng).test_client()
    payload = {"alerts": [
        {"status": "firing", "labels": {"alertname": "ServiceProbeFailed", "service": "api"},
         "startsAt": "2026-12-08T13:00:00Z"},
        {"status": "resolved", "labels": {"alertname": "ServiceProbeFailed", "service": "web"}},
    ]}
    assert client.post("/alerts", json=payload).status_code == 200
    assert len(opened) == 1 and opened[0][0] == "api"
    assert opened[0][1] == "alertmanager:ServiceProbeFailed" and opened[0][2] is not None


def test_diagnose_order_prefers_oom_over_crash(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", status="exited", exit_code=137, oom_killed=True,
          networks=["phoenix-frontend", "phoenix-backend"])
    assert diagnose(eng.s.services["api"], eng.s, d, eng.probe).cause == Cause.CONTAINER_OOM


def test_watchdog_detects_topology_drift_while_healthy(tmp_path):
    eng, d = make(tmp_path)
    opened = []
    eng.open_incident = lambda svc, src, first_seen=None, hint=None, background=True: opened.append((svc, src, hint))
    d.add("phoenix-web", networks=["phoenix-frontend"])
    d.add("phoenix-api", networks=["phoenix-frontend"])      # healthy probe, but backend missing
    eng.tick()
    assert opened == [("api", "watchdog:topology", Cause.NETWORK_DETACHED)]


# ------------------------------------------------------- audit fixes (AUDIT.md)
def test_disk_usage_is_portable_and_sane(tmp_path):
    """H5: disk_usage must work on every OS (os.statvfs does not exist on Windows)."""
    from phoenix.diagnose import disk_usage
    used = disk_usage(str(tmp_path))
    assert 0.0 <= used <= 1.0


def test_incidents_endpoint_snapshots_under_lock(tmp_path):
    """L2: GET /incidents must not iterate engine.active while another thread changes it."""
    from phoenix.models import Incident
    from phoenix.server import create_app
    eng, _ = make(tmp_path)

    class ProbeDict(dict):
        def values(self):
            assert eng.lock.locked(), "engine.active read without the lock"
            return super().values()

    eng.active = ProbeDict(api=Incident(id="INC-x", service="api", source="test", first_seen=0))
    resp = create_app(eng).test_client().get("/incidents")
    assert resp.status_code == 200
    assert [i["id"] for i in resp.get_json()["active"]] == ["INC-x"]


def test_unwritable_reports_dir_does_not_break_the_loop(tmp_path):
    """L3: a report that cannot be written is logged; the incident still closes."""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")                        # makedirs() on a file path fails
    eng, d = make(tmp_path, reports_dir=str(blocker / "reports"))
    d.add("phoenix-api", status="exited", exit_code=1, networks=["phoenix-frontend", "phoenix-backend"])
    inc = run(eng, "api")
    assert inc.state == State.RESOLVED
    assert "api" not in eng.active and eng.history[0] is inc


def test_unknown_playbook_step_is_rejected(tmp_path):
    """L1 (dead code removed): prune_images is still handled, unknown steps still raise."""
    eng, d = make(tmp_path)
    spec = eng.s.services["api"]
    diag = diagnose(spec, eng.s, d, eng.probe)
    assert playbooks.execute("prune_images", spec, diag, d) == "prune_images"
    with pytest.raises(ValueError):
        playbooks.execute("no-such-step", spec, diag, d)


# ------------------------------------------- found in the live run (Phase 3)
def test_transient_failure_is_verified_not_restarted(tmp_path):
    """A service that is healthy again when diagnosed (late alert, finished booting)
    must not be restarted: that would cause the outage we want to avoid."""
    eng, d = make(tmp_path)
    inc = run(eng, "web")                 # all containers healthy, probe passes
    assert inc.diagnosis.cause == Cause.TRANSIENT
    assert d.calls == []                  # no restart, no start, nothing
    assert inc.state == State.RESOLVED and inc.actions == []


def test_late_alertmanager_alert_after_watchdog_fix_does_nothing(tmp_path):
    eng, d = make(tmp_path)
    d.add("phoenix-api", status="exited", exit_code=1, networks=["phoenix-frontend", "phoenix-backend"])
    run(eng, "api")                       # watchdog path fixes it
    calls = list(d.calls)
    late = eng.open_incident("api", "alertmanager:ServiceProbeFailed", background=False)
    assert late.diagnosis.cause == Cause.TRANSIENT
    assert d.calls == calls               # the late alert caused no second action


def test_transient_that_fails_again_is_recovered(tmp_path):
    eng, d = make(tmp_path)
    real, web_probes = eng.probe, []

    def probe(spec):
        # web: healthy at the first probe (diagnosis), down afterwards until restarted
        if spec["svc"] == "web":
            web_probes.append(1)
            ok = len(web_probes) == 1 or ("restart", "phoenix-web") in d.calls
            return ProbeResult(ok, "ok" if ok else "down")
        return real(spec)
    eng.probe = probe
    inc = run(eng, "web")
    assert inc.diagnosis.cause == Cause.TRANSIENT
    assert ("restart", "phoenix-web") in d.calls
    assert inc.state == State.RESOLVED


def test_startup_grace_ignores_services_that_are_still_booting(tmp_path):
    eng, d = make(tmp_path, startup_grace=120)
    opened = []
    eng.open_incident = lambda svc, src, first_seen=None, hint=None, background=True: opened.append(svc)
    d.add("phoenix-web", status="created", exit_code=0, networks=["phoenix-frontend"])  # not started yet
    for _ in range(5):
        eng.tick()
    assert opened == []


def test_startup_grace_does_not_hide_a_failure_after_first_healthy(tmp_path):
    eng, d = make(tmp_path, startup_grace=120)
    opened = []
    eng.open_incident = lambda svc, src, first_seen=None, hint=None, background=True: opened.append(svc)
    eng.tick()                            # everything healthy once
    d.add("phoenix-web", status="exited", exit_code=1, networks=["phoenix-frontend"])
    eng.tick(); eng.tick()
    assert opened == ["web"]


def test_startup_grace_expires(tmp_path):
    eng, d = make(tmp_path, startup_grace=120)
    opened = []
    eng.open_incident = lambda svc, src, first_seen=None, hint=None, background=True: opened.append(svc)
    eng.started -= 121                    # responder has been up for 2 minutes
    d.add("phoenix-web", status="exited", exit_code=1, networks=["phoenix-frontend"])
    eng.tick(); eng.tick()
    assert opened == ["web"]


def test_watchdog_survives_docker_api_unavailable_at_startup(tmp_path):
    """Found live: baseline_all() raised (socket proxy not ready) outside the try,
    killing the watchdog thread while /health still said 'alive'."""
    import threading
    eng, d = make(tmp_path, watch_interval=0.01)
    real_state, failures = d.state, {"n": 3}

    def flaky_state(name, log_lines=20):
        if failures["n"] > 0:
            failures["n"] -= 1
            raise ConnectionError("socket-proxy: connection refused")
        return real_state(name, log_lines)
    d.state = flaky_state
    t = threading.Thread(target=eng.run_forever, daemon=True)
    t.start()
    import time as _t
    deadline = _t.time() + 2
    while not eng._baselined and _t.time() < deadline:
        _t.sleep(0.01)
    eng.stop(); t.join(1)
    assert eng._baselined                 # it retried and got there
    assert eng.watchdog_alive()


def test_health_reports_stalled_watchdog(tmp_path):
    from phoenix.server import create_app
    eng, _ = make(tmp_path)
    client = create_app(eng).test_client()
    assert client.get("/health").status_code == 200
    eng.last_tick -= 3600                 # no watchdog pass for an hour
    assert client.get("/health").status_code == 503


def test_escalated_service_is_not_reopened_every_tick(tmp_path):
    eng, d = make(tmp_path, failure_threshold=1)
    d.add("phoenix-api", health="unhealthy", networks=["phoenix-frontend", "phoenix-backend"])
    d.ineffective.update({"restart", "recreate"})
    inc = run(eng, "api")
    assert inc.state == State.ESCALATED
    opened = []
    eng.open_incident = lambda svc, src, **kw: opened.append(svc)
    eng.tick()
    eng.tick()
    assert "api" not in opened          # a human has it now
    eng.quiet_until["api"] = 0          # quiet period over
    eng.tick()
    assert "api" in opened
