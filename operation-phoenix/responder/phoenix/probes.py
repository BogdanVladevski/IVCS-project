"""Active health probes (HTTP and TCP). These are the responder's own eyes,
independent of Prometheus, so detection still works if monitoring is down."""
from __future__ import annotations

import socket
import time

import requests

from .models import ProbeResult


def probe(spec: dict) -> ProbeResult:
    kind = spec.get("type", "http")
    timeout = float(spec.get("timeout", 3))
    t0 = time.perf_counter()
    try:
        if kind == "http":
            r = requests.get(spec["url"], timeout=timeout)
            ms = (time.perf_counter() - t0) * 1000
            expected = spec.get("expect_status", 200)
            if r.status_code == expected:
                return ProbeResult(True, f"HTTP {r.status_code}", ms)
            return ProbeResult(False, f"HTTP {r.status_code} (expected {expected})", ms)
        if kind == "tcp":
            with socket.create_connection((spec["host"], int(spec["port"])), timeout=timeout):
                pass
            return ProbeResult(True, "TCP connect ok", (time.perf_counter() - t0) * 1000)
        return ProbeResult(False, f"unknown probe type {kind}")
    except requests.Timeout:
        return ProbeResult(False, f"timeout after {timeout}s", (time.perf_counter() - t0) * 1000)
    except (requests.ConnectionError, OSError) as exc:
        return ProbeResult(False, f"connection failed: {exc.__class__.__name__}", (time.perf_counter() - t0) * 1000)
