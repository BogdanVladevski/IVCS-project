"""Tests for the KVM backup VM healing path and the Control Room API.

libvirt is replaced by FakeVirsh (an in-memory VM), so these run anywhere.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from test_engine import make  # noqa: E402

from phoenix import server  # noqa: E402
from phoenix.config import ServiceSpec  # noqa: E402
from phoenix.models import Cause, ProbeResult, State  # noqa: E402
from phoenix.vm_ops import VirshOps, VMState  # noqa: E402


class FakeVirsh:
    """An in-memory VM: actions change its state like libvirt would."""

    def __init__(self, status="running", agent=True):
        self.status, self.agent, self.calls = status, agent, []
        self.exists = True
        self.ineffective = set()

    def available(self): return True
    def state(self, d): return VMState(self.exists, self.status if self.exists else "missing")
    def stats(self, d): return {"vcpus": 2, "mem_total_mb": 1024, "mem_used_mb": 300, "cpu_pct": 1.5}

    def ping(self, d, timeout=3):
        ok = self.exists and self.status == "running" and self.agent
        return ProbeResult(ok, "guest agent answered" if ok else "guest agent: no answer")

    def _act(self, name, status, agent=True):
        self.calls.append(name)
        if name not in self.ineffective:
            self.status, self.agent = status, agent
        return name

    def start(self, d): return self._act("start", "running")
    def resume(self, d): return self._act("resume", "running")
    def reset(self, d): return self._act("reset", "running")
    def revert(self, d, snap): return self._act(f"revert:{snap}", "running")
    def destroy(self, d): return self._act("destroy", "shut off")
    def suspend(self, d): return self._act("suspend", "paused")


def make_vm(tmp_path, **vm_kw):
    eng, d = make(tmp_path)
    eng.vm = FakeVirsh(**vm_kw)
    eng.s.services["backup-vm"] = ServiceSpec(
        "backup-vm", None, {"type": "vm-agent", "domain": "phoenix-backup"},
        kind="vm", domain="phoenix-backup", snapshot="phoenix-baseline", role="Backup server")
    return eng, d, eng.vm


def run(eng, service):
    return eng.open_incident(service, "test", background=False)


# ------------------------------------------------------------------ VM healing
def test_powered_off_vm_is_started(tmp_path):
    eng, _, vm = make_vm(tmp_path, status="shut off")
    inc = run(eng, "backup-vm")
    assert inc.diagnosis.cause == Cause.VM_STOPPED
    assert inc.state == State.RESOLVED and vm.calls == ["start"]


def test_frozen_vm_is_resumed(tmp_path):
    eng, _, vm = make_vm(tmp_path, status="paused")
    inc = run(eng, "backup-vm")
    assert inc.diagnosis.cause == Cause.VM_PAUSED
    assert inc.state == State.RESOLVED and vm.calls == ["resume"]


def test_hung_guest_is_reset(tmp_path):
    eng, _, vm = make_vm(tmp_path, agent=False)
    inc = run(eng, "backup-vm")
    assert inc.diagnosis.cause == Cause.VM_UNRESPONSIVE
    assert inc.state == State.RESOLVED and vm.calls == ["reset"]


def test_vm_reverts_to_snapshot_when_reset_does_not_help(tmp_path):
    eng, _, vm = make_vm(tmp_path, agent=False)
    vm.ineffective.add("reset")
    inc = run(eng, "backup-vm")
    assert vm.calls == ["reset", "revert:phoenix-baseline"]
    assert inc.state == State.RESOLVED


def test_missing_vm_goes_to_a_human(tmp_path):
    eng, _, vm = make_vm(tmp_path)
    vm.exists = False
    inc = run(eng, "backup-vm")
    assert inc.diagnosis.cause == Cause.VM_MISSING
    assert inc.state == State.ESCALATED and vm.calls == []


def test_watchdog_skips_vm_without_libvirt(tmp_path):
    eng, _, _ = make_vm(tmp_path)
    eng.vm = None
    eng.tick()
    assert "backup-vm" not in eng.active
    assert eng.last_probe["backup-vm"].detail == "unavailable"


def test_watchdog_detects_powered_off_vm(tmp_path):
    eng, _, vm = make_vm(tmp_path)
    vm.status = "shut off"
    eng.s.failure_threshold = 1
    opened = []
    eng.open_incident = lambda svc, src, **kw: opened.append(svc)
    eng.tick()
    assert opened == ["backup-vm"]


def test_virsh_stats_and_missing_domain_parsing():
    out = {
        ("domstate", "x"): (1, "error: failed to get domain 'x'"),
        ("domstats",): (0, "Domain: 'x'\n  state.state=1\n  cpu.time=2000000000\n  balloon.current=1048576\n"
                           "  balloon.unused=524288\n  vcpu.current=2\n"),
    }

    def runner(args, timeout):
        return out.get(tuple(args[:2])) or out.get(tuple(args[:1])) or (0, "")

    v = VirshOps(runner=runner)
    assert v.state("x").exists is False
    s = v.stats("x")
    assert s["vcpus"] == 2 and s["mem_total_mb"] == 1024 and s["mem_used_mb"] == 512


# ------------------------------------------------------------------ Control Room
def client(tmp_path, **kw):
    eng, d, vm = make_vm(tmp_path, **kw)
    mon = server.Monitor(eng)
    return eng, d, vm, mon, server.create_app(eng, mon).test_client()


def test_status_endpoint_lists_every_service(tmp_path):
    eng, _, _, mon, c = client(tmp_path)
    eng.tick()
    mon.data["backup-vm"] = mon._one(eng.s.services["backup-vm"])
    j = c.get("/api/status").get_json()
    names = {s["name"]: s for s in j["services"]}
    assert set(names) == {"web", "api", "db", "backup-vm"}
    assert names["backup-vm"]["status"] == "healthy" and names["backup-vm"]["kind"] == "vm"
    assert names["backup-vm"]["mem_total_mb"] == 1024
    assert isinstance(names["web"]["cpu_history"], list)
    assert j["kpis"]["incidents"] == 0 and j["vm_available"] is True


def test_status_shows_healing_while_incident_is_active(tmp_path):
    eng, _, _, _, c = client(tmp_path)
    eng.active["api"] = type("I", (), {"diagnosis": None, "state": State.RECOVERING})()
    word, detail = server._service_status(eng, "api", {})
    assert word == "healing" and "recovering" in detail


def test_status_reports_backup_file(tmp_path):
    eng, _, _, _, c = client(tmp_path)
    eng.s.backups_dir = str(tmp_path)
    (tmp_path / "status.json").write_text(json.dumps({"last_backup": "2026-12-08T10:00:00+01:00", "ok": True}))
    assert c.get("/api/status").get_json()["backup"]["ok"] is True


def test_chaos_requires_json_content_type(tmp_path):
    _, d, _, _, c = client(tmp_path)
    r = c.post("/api/chaos/kill-api", data="x", content_type="application/x-www-form-urlencoded")
    assert r.status_code == 415 and d.calls == []


def test_chaos_refuses_other_origins(tmp_path):
    _, _, _, _, c = client(tmp_path)
    r = c.post("/api/chaos/kill-api", json={}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403


def test_chaos_unknown_action(tmp_path):
    _, _, _, _, c = client(tmp_path)
    assert c.post("/api/chaos/rm-rf", json={}).status_code == 404


def test_chaos_vm_poweroff_calls_virsh_destroy(tmp_path):
    _, _, vm, _, c = client(tmp_path)
    r = c.post("/api/chaos/vm-poweroff", json={}, headers={"Origin": "http://localhost"})
    assert r.status_code == 200 and vm.calls == ["destroy"] and vm.status == "shut off"


def test_chaos_break_config_appends_to_managed_file(tmp_path):
    eng, _, _, _, c = client(tmp_path)
    managed = tmp_path / "default.conf"
    managed.write_text("server {}\n")
    eng.s.services["web"].config_managed = str(managed)
    assert c.post("/api/chaos/break-config", json={}).status_code == 200
    assert "server_tokens on;" in managed.read_text()


def test_chaos_error_is_reported_not_raised(tmp_path):
    eng, _, _, _, c = client(tmp_path)
    eng.vm = None
    r = c.post("/api/chaos/vm-freeze", json={})
    assert r.status_code == 409 and "libvirt" in r.get_json()["error"]


def test_control_room_page_is_served(tmp_path):
    _, _, _, _, c = client(tmp_path)
    r = c.get("/")
    assert r.status_code == 200 and b"Control Room" in r.data
