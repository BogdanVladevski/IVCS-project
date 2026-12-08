"""
Operation Phoenix - "Phoenix Shop" API
=======================================
A deliberately small business API for a managed IT services company: a service
catalogue (table "products") and customer orders. It stands in for the workload
of a small business. It exposes:

  GET  /health          liveness  - is the process able to answer at all?
  GET  /ready           readiness - can it reach PostgreSQL and Redis?
  GET  /metrics         Prometheus metrics
  GET  /api/products    service catalogue (PostgreSQL, cached in Redis)
  POST /api/orders      create an order
  GET  /api/orders      list the latest orders

and, only when CHAOS_ENABLED=true and the right X-Chaos-Token is sent, a few
fault-injection endpoints used during the demo:

  POST /chaos/hang      liveness endpoint stops answering (simulated deadlock)
  POST /chaos/leak      allocate memory until the container's cgroup limit
                        triggers the kernel OOM killer
  POST /chaos/crash     the process exits with status 1
  POST /chaos/cpu       burn CPU for N seconds

The server is Waitress (single process, many threads). That is a conscious
choice: with one process the OOM killer and crashes hit PID 1, so Docker sees
the real failure (exit code 137 / OOMKilled) instead of a pre-fork master
silently respawning a worker.
"""
import json
import os
import threading
import time

from flask import Flask, Response, jsonify, request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

APP_VERSION = os.getenv("APP_VERSION", "1.0.0")
DB_DSN = os.getenv("DATABASE_URL", "")           # empty -> DB checks skipped
REDIS_URL = os.getenv("REDIS_URL", "")            # empty -> cache disabled
CHAOS_ENABLED = os.getenv("CHAOS_ENABLED", "false").lower() == "true"
CHAOS_TOKEN = os.getenv("CHAOS_TOKEN", "")

app = Flask(__name__)

REQUESTS = Counter("phoenix_api_requests_total", "HTTP requests", ["endpoint", "status"])
LATENCY = Histogram("phoenix_api_request_seconds", "Request latency", ["endpoint"])
READY = Gauge("phoenix_api_ready", "1 when all dependencies are reachable")
CHAOS = Counter("phoenix_api_chaos_injections_total", "Chaos faults injected", ["fault"])

_state = {"hang": False, "started": time.time()}
_leak = []


# ---------------------------------------------------------------- dependencies
def _db():
    import psycopg  # imported lazily so the app starts even without the driver
    return psycopg.connect(DB_DSN, connect_timeout=2)


def _cache():
    if not REDIS_URL:
        return None
    import redis
    return redis.Redis.from_url(REDIS_URL, socket_timeout=1, socket_connect_timeout=1)


def check_dependencies():
    result = {}
    if DB_DSN:
        try:
            with _db() as conn:
                conn.execute("SELECT 1")
            result["postgres"] = "up"
        except Exception as exc:  # noqa: BLE001 - we want every failure reported
            result["postgres"] = f"down: {exc.__class__.__name__}"
    if REDIS_URL:
        try:
            _cache().ping()
            result["redis"] = "up"
        except Exception as exc:  # noqa: BLE001
            result["redis"] = f"down: {exc.__class__.__name__}"
    return result


# ---------------------------------------------------------------- middleware
@app.before_request
def _start_timer():
    request._t0 = time.perf_counter()
    if _state["hang"] and not request.path.startswith("/chaos"):
        # Simulated deadlock: every request blocks far longer than any probe timeout.
        time.sleep(3600)


@app.after_request
def _record(resp):
    ep = request.url_rule.rule if request.url_rule else "unknown"
    REQUESTS.labels(ep, resp.status_code).inc()
    LATENCY.labels(ep).observe(time.perf_counter() - getattr(request, "_t0", time.perf_counter()))
    return resp


def _chaos_allowed():
    return CHAOS_ENABLED and CHAOS_TOKEN and request.headers.get("X-Chaos-Token") == CHAOS_TOKEN


# ---------------------------------------------------------------- probes
@app.get("/health")
def health():
    return jsonify(status="alive", version=APP_VERSION, uptime_s=round(time.time() - _state["started"], 1))


@app.get("/ready")
def ready():
    deps = check_dependencies()
    ok = all(v == "up" for v in deps.values())
    READY.set(1 if ok else 0)
    return jsonify(ready=ok, dependencies=deps), (200 if ok else 503)


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


# ---------------------------------------------------------------- business API
@app.get("/")
def index():
    return jsonify(service="phoenix-shop-api", version=APP_VERSION)


@app.get("/api/products")
def products():
    cache = None
    try:
        cache = _cache()
        if cache is not None:
            hit = cache.get("products")
            if hit:
                return jsonify(source="cache", products=json.loads(hit))
    except Exception:  # noqa: BLE001 - cache failure must not break the shop
        cache = None
    if not DB_DSN:
        return jsonify(source="static", products=[{"id": 1, "name": "Demo service", "price": 1.0}])
    with _db() as conn:
        rows = conn.execute("SELECT id, name, price FROM products ORDER BY id").fetchall()
    items = [{"id": r[0], "name": r[1], "price": float(r[2])} for r in rows]
    if cache is not None:
        try:
            cache.setex("products", 30, json.dumps(items))
        except Exception:  # noqa: BLE001
            pass
    return jsonify(source="database", products=items)


@app.post("/api/orders")
def create_order():
    body = request.get_json(silent=True) or {}
    try:
        product_id, qty = int(body.get("product_id") or 0), int(body.get("quantity", 1))
    except (TypeError, ValueError):
        product_id, qty = 0, 0
    if product_id < 1 or qty < 1:
        # Bad client input is a 400, not a 500: it must not count as a server
        # error in the ApiHighErrorRate alert.
        return jsonify(error="product_id and quantity >= 1 required"), 400
    with _db() as conn:
        row = conn.execute(
            "INSERT INTO orders (product_id, quantity) SELECT id, %s FROM products WHERE id = %s "
            "RETURNING id, created_at",
            (qty, product_id),
        ).fetchone()
    if row is None:
        return jsonify(error=f"unknown product {product_id}"), 400
    return jsonify(order_id=row[0], created_at=row[1].isoformat()), 201


@app.get("/api/orders")
def list_orders():
    with _db() as conn:
        rows = conn.execute(
            "SELECT o.id, p.name, o.quantity, o.created_at FROM orders o "
            "JOIN products p ON p.id = o.product_id ORDER BY o.id DESC LIMIT 20"
        ).fetchall()
    return jsonify(orders=[{"id": r[0], "product": r[1], "quantity": r[2], "created_at": r[3].isoformat()} for r in rows])


# ---------------------------------------------------------------- chaos
@app.post("/chaos/<fault>")
def chaos(fault):
    if not _chaos_allowed():
        return jsonify(error="chaos disabled"), 403
    CHAOS.labels(fault).inc()
    if fault == "hang":
        _state["hang"] = True
        return jsonify(injected="hang")
    if fault == "crash":
        threading.Timer(0.5, lambda: os._exit(1)).start()
        return jsonify(injected="crash")
    if fault == "leak":
        def leak():
            while True:
                _leak.append(bytearray(32 * 1024 * 1024))  # 32 MiB per step
                time.sleep(0.2)
        threading.Thread(target=leak, daemon=True).start()
        return jsonify(injected="leak")
    if fault == "cpu":
        seconds = int(request.args.get("seconds", 60))
        def burn():
            end = time.time() + seconds
            while time.time() < end:
                pass
        for _ in range(os.cpu_count() or 1):
            threading.Thread(target=burn, daemon=True).start()
        return jsonify(injected="cpu", seconds=seconds)
    return jsonify(error=f"unknown fault {fault}"), 404


if __name__ == "__main__":
    from waitress import serve
    serve(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), threads=8, channel_timeout=30)
