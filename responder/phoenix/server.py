"""HTTP interface of the responder, including the Control Room web page.

  GET  /                    the Control Room (one page: live status, break buttons, incidents)
  GET  /api/status          everything the Control Room shows, as JSON
  GET  /api/processes/<svc> processes inside a container (like `docker top`)
  POST /api/chaos/<action>  break something on purpose (the Control Room buttons)
  POST /alerts              external alert webhook (Alertmanager format), optional
  POST /incidents/<svc>     open an incident manually
  GET  /incidents           active + recent incidents (JSON)
  GET  /incidents/<id>      one incident report (Markdown)
  GET  /metrics             Prometheus-format metrics (MTTR, incidents, actions...)
  GET  /health              liveness of the responder itself
"""
from __future__ import annotations

import json
import logging
import os
import statistics
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests
from flask import Flask, Response, abort, jsonify, request, send_from_directory
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from . import config
from .docker_ops import DockerOps
from .engine import Engine
from .models import Cause
from .vm_ops import VirshOps

log = logging.getLogger("phoenix.server")
STATIC = os.path.join(os.path.dirname(__file__), "static")

ALERT_HINTS = {
    "ContainerOOMKilled": Cause.CONTAINER_OOM,
    "HostDiskPressure": Cause.DISK_PRESSURE,
}

# Every Control Room button: what it breaks and how it is expected to heal.
CHAOS_ACTIONS = {
    "kill-api":     ("api", "Kill the API process (docker kill)"),
    "delete-api":   ("api", "Delete the API container (docker rm -f)"),
    "hang-api":     ("api", "Make the API hang (deadlock)"),
    "leak-api":     ("api", "Make the API leak memory until it is OOM-killed"),
    "stop-db":      ("db", "Stop the database (docker stop)"),
    "freeze-web":   ("web", "Freeze the website (docker pause)"),
    "break-config": ("web", "Put a wrong setting into the website's config file"),
    "vm-poweroff":  ("backup-vm", "Pull the plug on the backup VM (virsh destroy)"),
    "vm-freeze":    ("backup-vm", "Freeze the backup VM (virsh suspend)"),
}


class Monitor:
    """Collects CPU / memory / state of every service in the background.

    `docker stats` needs about a second per container, so it runs in its own
    thread and the Control Room only reads the latest numbers.
    """

    def __init__(self, engine: Engine, interval: float = 2.0):
        self.engine = engine
        self.interval = interval
        self.data: dict[str, dict] = {}
        self.cpu_history: dict[str, deque] = {}     # last 60 CPU samples per service, for the line charts
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="stats")

    def _one(self, spec) -> dict:
        e = self.engine
        try:
            if spec.kind == "vm":
                if e.vm is None or not e.vm.available():
                    return {"state": "unavailable", "detail": "libvirt not reachable from the responder"}
                st = e.vm.state(spec.domain)
                if not st.exists:
                    return {"state": "missing", "detail": "VM not created yet (vm/phoenix-vm.sh create)"}
                out = {"state": st.status}
                if st.status == "running":
                    out.update(e.vm.stats(spec.domain))
                return out
            st = e.docker.state(spec.container, log_lines=0)
            out = {"state": st.status, "health": st.health, "restarts": st.restart_count}
            if st.status == "running":
                out.update(e.docker.stats(spec.container))
            return out
        except Exception as exc:  # noqa: BLE001 - monitoring must never crash
            return {"state": "unknown", "detail": str(exc)[:200]}

    def run_forever(self) -> None:
        while True:
            specs = list(self.engine.s.services.values())
            for spec, res in zip(specs, self._pool.map(self._one, specs)):
                self.data[spec.name] = res
                cpu = res.get("cpu_pct")
                self.cpu_history.setdefault(spec.name, deque(maxlen=60)).append(cpu if isinstance(cpu, (int, float)) else 0)
            time.sleep(self.interval)


def _service_status(engine: Engine, name: str, mon: dict) -> tuple[str, str]:
    """One word for the tile colour + a short explanation."""
    inc = engine.active.get(name)
    if inc is not None:
        cause = inc.diagnosis.cause.value if inc.diagnosis else "diagnosing"
        return "healing", f"{inc.state.value}: {cause.replace('_', ' ')}"
    if mon.get("state") in ("unavailable", "missing"):
        return "unavailable", mon.get("detail", "")
    r = engine.last_probe.get(name)
    if r is None:
        return "starting", "waiting for first check"
    if r.ok:
        return "healthy", r.detail
    return "down", r.detail


def _backup_status(settings) -> dict:
    path = os.path.join(settings.backups_dir, "status.json")
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _kpis(history) -> dict:
    done = list(history)
    mttrs = [i.mttr for i in done if i.mttr is not None]
    return {
        "incidents": len(done),
        "healed": sum(1 for i in done if i.state.value == "resolved"),
        "escalated": sum(1 for i in done if i.state.value == "escalated"),
        "mttr_median": round(statistics.median(mttrs), 1) if mttrs else None,
        "mttr_last": round(mttrs[0], 1) if mttrs else None,
    }


def _incident_row(inc) -> dict:
    actions = [f"{a.name.split(':', 1)[-1]}{'' if a.ok else ' (failed)'}" for a in inc.actions]
    if not actions and inc.diagnosis and inc.diagnosis.cause == Cause.DEPENDENCY_DOWN:
        actions = [f"waited for {inc.diagnosis.target} to be fixed"]
    return {
        "id": inc.id,
        "service": inc.service,
        "state": inc.state.value,
        "cause": inc.diagnosis.cause.value if inc.diagnosis else None,
        "summary": inc.diagnosis.summary if inc.diagnosis else "",
        "actions": actions,
        "detected_at": inc.detected_at,
        "mttr": None if inc.mttr is None else round(inc.mttr, 1),
    }


def break_it(action: str, engine: Engine) -> str:
    """Carry out one Control Room button. Returns a human-readable message."""
    s = engine.s
    svc = s.services[CHAOS_ACTIONS[action][0]]
    if action == "kill-api":
        return engine.docker.kill(svc.container)
    if action == "delete-api":
        return engine.docker.remove(svc.container)
    if action == "stop-db":
        return engine.docker.stop(svc.container)
    if action == "freeze-web":
        return engine.docker.pause(svc.container)
    if action in ("hang-api", "leak-api"):
        fault = action.split("-")[0]
        r = requests.post(f"http://{svc.name}:8000/chaos/{fault}",
                          headers={"X-Chaos-Token": s.chaos_token}, timeout=3)
        r.raise_for_status()
        return f"API told to {fault}"
    if action == "break-config":
        with open(svc.config_managed, "a", encoding="utf-8") as fh:
            fh.write("\n# changed by hand, by mistake\nserver_tokens on;\n")
        return "a wrong line was added to the website's config file"
    if action in ("vm-poweroff", "vm-freeze"):
        if engine.vm is None or not engine.vm.available():
            raise RuntimeError("libvirt is not reachable: no VM on this machine")
        return engine.vm.destroy(svc.domain) if action == "vm-poweroff" else engine.vm.suspend(svc.domain)
    raise ValueError(action)


def create_app(engine: Engine, monitor: Monitor | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)

    # ------------------------------------------------------------ Control Room
    @app.get("/")
    def control_room():
        return send_from_directory(STATIC, "control_room.html")

    @app.get("/api/status")
    def status():
        mon = monitor.data if monitor else {}
        services = []
        for name, spec in engine.s.services.items():
            m = mon.get(name, {})
            word, detail = _service_status(engine, name, m)
            services.append({"name": name, "role": spec.role, "kind": spec.kind,
                             "status": word, "detail": detail, **{k: v for k, v in m.items() if k != "detail"},
                             "cpu_history": list(monitor.cpu_history.get(name, [])) if monitor else []})
        with engine.lock:
            history = list(engine.history)[:100]
            active = list({id(v): v for v in engine.active.values()}.values())
        return jsonify(
            time=time.time(),
            services=services,
            active=[_incident_row(i) for i in active],
            recent=[_incident_row(i) for i in history[:12]],
            kpis=_kpis(history),
            backup=_backup_status(engine.s),
            vm_available=bool(engine.vm and engine.vm.available()),
            watchdog_seconds=engine.s.watch_interval,
        )

    @app.get("/api/processes/<service>")
    def processes(service):
        spec = engine.s.services.get(service)
        if spec is None or spec.kind != "container":
            return jsonify(error="processes are listed for containers only"), 404
        return jsonify(service=service, processes=engine.docker.top(spec.container))

    @app.post("/api/chaos/<action>")
    def chaos(action):
        # CSRF guard: a web page on another site cannot send a JSON POST here
        # without a CORS preflight, and we never answer preflights.
        if not request.is_json:
            return jsonify(error="send Content-Type: application/json"), 415
        origin = request.headers.get("Origin")
        if origin and origin.split("://", 1)[-1] != request.host:
            return jsonify(error="cross-origin request refused"), 403
        if action not in CHAOS_ACTIONS:
            return jsonify(error=f"unknown action {action}"), 404
        try:
            msg = break_it(action, engine)
        except Exception as exc:  # noqa: BLE001 - shown to the presenter
            log.warning("chaos %s failed: %s", action, exc)
            return jsonify(error=str(exc)[:300]), 409
        log.info("CHAOS %s: %s", action, msg)
        return jsonify(action=action, target=CHAOS_ACTIONS[action][0], message=msg)

    # ------------------------------------------------------------ incidents API
    @app.post("/alerts")
    def alerts():
        payload = request.get_json(force=True, silent=True) or {}
        opened = []
        for alert in payload.get("alerts", []):
            if alert.get("status") != "firing":
                continue
            labels = alert.get("labels", {})
            service = labels.get("service", "")
            starts = alert.get("startsAt")
            first_seen = None
            if starts and not starts.startswith("0001"):
                try:
                    first_seen = datetime.fromisoformat(starts.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    pass
            inc = engine.open_incident(service, f"alertmanager:{labels.get('alertname', '?')}",
                                       first_seen=first_seen, hint=ALERT_HINTS.get(labels.get("alertname")))
            if inc:
                opened.append(inc.id)
        return jsonify(opened=opened)

    @app.post("/incidents/<service>")
    def manual(service):
        inc = engine.open_incident(service, "manual")
        return (jsonify(opened=inc.id), 202) if inc else (jsonify(error="already active or unknown"), 409)

    @app.get("/incidents")
    def incidents():
        # Copy under the engine lock: incident threads add and remove entries
        # concurrently, and iterating a dict/deque while it changes raises.
        with engine.lock:
            active = list({id(v): v for v in engine.active.values()}.values())
            recent = list(engine.history)[:50]
        return jsonify(active=[i.to_dict() for i in active], recent=[i.to_dict() for i in recent])

    @app.get("/incidents/<incident_id>")
    def incident(incident_id):
        path = os.path.join(engine.s.reports_dir, os.path.basename(incident_id) + ".md")
        if not os.path.exists(path):
            abort(404)
        with open(path, encoding="utf-8") as fh:
            return Response(fh.read(), mimetype="text/markdown")

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)

    @app.get("/health")
    def health():
        # Unhealthy (503) if the watchdog thread is stuck or dead: the Docker
        # HEALTHCHECK then marks the responder unhealthy instead of hiding it.
        if not engine.watchdog_alive():
            return jsonify(status="watchdog stalled", last_tick=engine.last_tick), 503
        return jsonify(status="alive", active_incidents=len(engine.active))

    return app


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = config.load()
    engine = Engine(settings, DockerOps(), vm=VirshOps())
    monitor = Monitor(engine)
    threading.Thread(target=engine.run_forever, daemon=True, name="watchdog").start()
    threading.Thread(target=monitor.run_forever, daemon=True, name="monitor").start()
    from waitress import serve
    serve(create_app(engine, monitor), host="0.0.0.0", port=int(os.getenv("PORT", "9095")), threads=8)


if __name__ == "__main__":
    main()
