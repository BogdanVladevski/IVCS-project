"""Thin wrapper around the Docker Engine API (docker SDK for Python).

Everything the responder does to containers goes through this class, which
keeps the rest of the code testable (tests swap in a fake) and makes the
privileged surface easy to review: inspect, start, restart, unpause, update,
network connect, create/remove (recreate) and image prune. In docker-compose
the responder reaches the Engine through a socket proxy that only allows
these endpoint groups, instead of mounting /var/run/docker.sock directly.
"""
from __future__ import annotations

import copy
import logging

import docker
from docker.errors import APIError, NotFound

from .models import ContainerState

log = logging.getLogger("phoenix.docker")


class DockerOps:
    def __init__(self, client=None):
        self.client = client or docker.from_env(timeout=30)
        # Known-good specs, captured while containers are healthy. Used to
        # recreate a container that was deleted or is beyond repair.
        self.baselines: dict[str, dict] = {}

    # ------------------------------------------------------------ inspection
    def state(self, name: str, log_lines: int = 20) -> ContainerState:
        try:
            c = self.client.containers.get(name)
        except NotFound:
            return ContainerState(exists=False)
        s = c.attrs["State"]
        health = (s.get("Health") or {}).get("Status")
        try:
            tail = c.logs(tail=log_lines).decode("utf-8", "replace")
        except APIError:
            tail = ""
        return ContainerState(
            exists=True,
            status=s.get("Status", "unknown"),
            exit_code=s.get("ExitCode"),
            oom_killed=bool(s.get("OOMKilled")),
            health=health,
            restart_count=c.attrs.get("RestartCount", 0),
            networks=sorted((c.attrs["NetworkSettings"].get("Networks") or {}).keys()),
            memory_limit=c.attrs["HostConfig"].get("Memory", 0) or 0,
            log_tail=tail[-2000:],
        )

    def capture_baseline(self, name: str) -> bool:
        """Remember how a healthy container was created."""
        try:
            c = self.client.containers.get(name)
        except NotFound:
            return False
        a = c.attrs
        nets = a["NetworkSettings"].get("Networks") or {}
        self.baselines[name] = {
            "image": a["Config"]["Image"],
            "config": copy.deepcopy(a["Config"]),
            "host_config": copy.deepcopy(a["HostConfig"]),
            "networks": {
                n: {"aliases": [x for x in (v.get("Aliases") or []) if x != a["Config"].get("Hostname")]}
                for n, v in nets.items()
            },
        }
        return True

    # ------------------------------------------------------------ actions
    def start(self, name: str) -> str:
        self.client.containers.get(name).start()
        return "started"

    def restart(self, name: str, timeout: int = 10) -> str:
        self.client.containers.get(name).restart(timeout=timeout)
        return "restarted"

    def unpause(self, name: str) -> str:
        self.client.containers.get(name).unpause()
        return "unpaused"

    def reconnect(self, name: str, network: str, aliases: list | None = None) -> str:
        net = self.client.networks.get(network)
        net.connect(name, aliases=aliases or None)
        return f"connected to {network}"

    def set_memory(self, name: str, limit_bytes: int) -> str:
        # memswap must be >= memory; keep swap equal to memory (no swap).
        self.client.containers.get(name).update(mem_limit=limit_bytes, memswap_limit=limit_bytes)
        return f"memory limit set to {limit_bytes // (1024 * 1024)} MiB"

    def recreate(self, name: str) -> str:
        """Remove (if present) and create the container again from its baseline."""
        spec = self.baselines.get(name)
        if not spec:
            raise RuntimeError(f"no baseline captured for {name}")
        try:
            self.client.containers.get(name).remove(force=True)
        except NotFound:
            pass
        api = self.client.api
        cfg = spec["config"]
        networks = spec["networks"]
        first = next(iter(networks), None)
        networking_config = None
        if first:
            networking_config = api.create_networking_config(
                {first: api.create_endpoint_config(aliases=networks[first]["aliases"] or None)}
            )
        host_config = {k: v for k, v in spec["host_config"].items() if v not in (None, "", [], {})}
        created = api.create_container(
            image=spec["image"],
            name=name,
            command=cfg.get("Cmd"),
            entrypoint=cfg.get("Entrypoint"),
            environment=cfg.get("Env"),
            labels=cfg.get("Labels"),
            user=cfg.get("User") or None,
            working_dir=cfg.get("WorkingDir") or None,
            healthcheck=cfg.get("Healthcheck"),
            host_config=host_config,
            networking_config=networking_config,
        )
        for net, opts in list(networks.items())[1:]:
            self.client.networks.get(net).connect(created["Id"], aliases=opts["aliases"] or None)
        api.start(created["Id"])
        return f"recreated from baseline image {spec['image']}"

    # ------------------------------------------------------------ chaos (Control Room buttons)
    def kill(self, name: str) -> str:
        self.client.containers.get(name).kill()
        return f"{name} killed (SIGKILL)"

    def stop(self, name: str) -> str:
        self.client.containers.get(name).stop(timeout=2)
        return f"{name} stopped"

    def pause(self, name: str) -> str:
        self.client.containers.get(name).pause()
        return f"{name} frozen (paused)"

    def remove(self, name: str) -> str:
        self.client.containers.get(name).remove(force=True)
        return f"{name} deleted"

    # ------------------------------------------------------------ monitoring
    def stats(self, name: str) -> dict:
        """CPU %, memory and process count, like one line of `docker stats`."""
        try:
            s = self.client.containers.get(name).stats(stream=False)
        except (NotFound, APIError):
            return {}
        cpu, pre = s.get("cpu_stats", {}), s.get("precpu_stats", {})
        cpu_delta = cpu.get("cpu_usage", {}).get("total_usage", 0) - pre.get("cpu_usage", {}).get("total_usage", 0)
        sys_delta = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
        ncpu = cpu.get("online_cpus") or len(cpu.get("cpu_usage", {}).get("percpu_usage") or []) or 1
        mem = s.get("memory_stats", {})
        used = mem.get("usage", 0) - (mem.get("stats", {}).get("inactive_file", 0) or 0)
        return {
            "cpu_pct": round(cpu_delta / sys_delta * ncpu * 100, 1) if sys_delta > 0 and cpu_delta >= 0 else 0.0,
            "mem_used_mb": round(max(used, 0) / 2**20, 1),
            "mem_limit_mb": round(mem.get("limit", 0) / 2**20) if mem.get("limit") else None,
            "pids": s.get("pids_stats", {}).get("current"),
        }

    def top(self, name: str) -> list:
        """Processes inside the container, like `docker top`."""
        try:
            t = self.client.containers.get(name).top()
        except (NotFound, APIError):
            return []
        titles = t.get("Titles", [])
        return [dict(zip(titles, row)) for row in t.get("Processes") or []]

    def prune_images(self) -> str:
        res = self.client.images.prune(filters={"dangling": True})
        freed = (res or {}).get("SpaceReclaimed", 0) or 0
        try:
            bc = self.client.api.prune_builds()
            freed += (bc or {}).get("SpaceReclaimed", 0) or 0
        except APIError:
            pass
        return f"reclaimed {freed // (1024 * 1024)} MiB (dangling images + build cache)"
