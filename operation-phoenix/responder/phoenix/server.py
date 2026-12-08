"""HTTP interface of the responder.

  POST /alerts              Alertmanager webhook receiver
  POST /incidents/<svc>     open an incident manually (used in the demo)
  GET  /incidents           active + recent incidents (JSON)
  GET  /incidents/<id>      one incident report (Markdown)
  GET  /metrics             Prometheus metrics (MTTR, incidents, actions...)
  GET  /health              liveness of the responder itself
"""
from __future__ import annotations

import logging
import os
import threading
from datetime import datetime

from flask import Flask, Response, abort, jsonify, request
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from . import config
from .docker_ops import DockerOps
from .engine import Engine
from .models import Cause

ALERT_HINTS = {
    "ContainerOOMKilled": Cause.CONTAINER_OOM,
    "HostDiskPressure": Cause.DISK_PRESSURE,
}


def create_app(engine: Engine) -> Flask:
    app = Flask(__name__)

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
    engine = Engine(settings, DockerOps())
    threading.Thread(target=engine.run_forever, daemon=True, name="watchdog").start()
    from waitress import serve
    serve(create_app(engine), host="0.0.0.0", port=int(os.getenv("PORT", "9095")), threads=8)


if __name__ == "__main__":
    main()
