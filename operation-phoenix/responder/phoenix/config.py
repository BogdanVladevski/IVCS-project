"""Loads phoenix.yml (path from PHOENIX_CONFIG) into plain dataclasses."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional

import yaml


@dataclass
class ServiceSpec:
    name: str
    container: str
    probe: dict
    depends_on: list = field(default_factory=list)
    networks: list = field(default_factory=list)
    config_managed: Optional[str] = None     # path of the running (bind-mounted) config
    config_baseline: Optional[str] = None    # path of the known-good copy
    max_memory_mb: int = 1024                # ceiling for automatic OOM mitigation


@dataclass
class Settings:
    services: dict
    watch_interval: float = 5.0
    failure_threshold: int = 2
    startup_grace: float = 120.0             # s after responder start: ignore services never seen healthy
    verify_successes: int = 3
    verify_interval: float = 2.0
    verify_timeout: float = 60.0
    max_attempts: int = 3
    flap_window: float = 600.0
    flap_limit: int = 3
    disk_path: str = "/"
    disk_threshold: float = 0.90
    notify_webhook: str = ""
    reports_dir: str = "/reports"


def load(path: Optional[str] = None) -> Settings:
    path = path or os.getenv("PHOENIX_CONFIG", "/etc/phoenix/phoenix.yml")
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)

    services = {}
    for s in raw["services"]:
        cfg = s.get("config") or {}
        services[s["name"]] = ServiceSpec(
            name=s["name"],
            container=s["container"],
            probe=s["probe"],
            depends_on=s.get("depends_on", []),
            networks=s.get("networks", []),
            config_managed=cfg.get("managed"),
            config_baseline=cfg.get("baseline"),
            max_memory_mb=s.get("max_memory_mb", 1024),
        )

    w, v, e, h = (raw.get(k, {}) for k in ("watchdog", "verification", "escalation", "host"))
    return Settings(
        services=services,
        watch_interval=w.get("interval_seconds", 5),
        failure_threshold=w.get("failure_threshold", 2),
        startup_grace=w.get("startup_grace_seconds", 120),
        verify_successes=v.get("successes_required", 3),
        verify_interval=v.get("interval_seconds", 2),
        verify_timeout=v.get("timeout_seconds", 60),
        max_attempts=e.get("max_attempts", 3),
        flap_window=e.get("flap_window_seconds", 600),
        flap_limit=e.get("flap_limit", 3),
        notify_webhook=os.getenv("PHOENIX_NOTIFY_WEBHOOK", e.get("notify_webhook", "")),
        disk_path=h.get("disk_path", "/"),
        disk_threshold=h.get("disk_threshold", 0.90),
        reports_dir=os.getenv("PHOENIX_REPORTS", raw.get("reports_dir", "/reports")),
    )
