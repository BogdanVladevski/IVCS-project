"""Run every failure scenario against the live e2e stack and record the outcome."""
import json
import subprocess
import sys
import time

import requests

R = "http://localhost:9095"


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def chaos(fault):
    code = ("import urllib.request as u; r=u.Request('http://127.0.0.1:8000/chaos/%s', method='POST', "
            "headers={'X-Chaos-Token':'test-token'}); print(u.urlopen(r, timeout=3).read().decode())" % fault)
    return sh(f'docker exec phoenix-api python -c "{code}"')


def wait_for_incident(before, service, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        data = requests.get(f"{R}/incidents", timeout=5).json()
        done = [i for i in data["recent"] if i["id"] not in before and i["service"] == service]
        if done:
            return done[0]
        time.sleep(1)
    return None


def known():
    return {i["id"] for i in requests.get(f"{R}/incidents", timeout=5).json()["recent"]}


def healthy_all(timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if not requests.get(f"{R}/incidents", timeout=5).json()["active"]:
            st = sh("docker inspect -f '{{.State.Status}}' phoenix-api phoenix-web phoenix-db").stdout.split()
            if st == ["running"] * 3:
                return True
        time.sleep(1)
    return False


SCENARIOS = [
    ("S1 API process killed (SIGKILL)", "api", lambda: sh("docker kill phoenix-api")),
    ("S2 Database container stopped", "db", lambda: sh("docker stop -t 1 phoenix-db")),
    ("S3 API deadlock / hang", "api", lambda: chaos("hang")),
    ("S4 API memory leak -> OOM kill", "api", lambda: chaos("leak")),
    ("S5 Web container paused (frozen)", "web", lambda: sh("docker pause phoenix-web")),
    ("S6 API detached from backend network", "api", lambda: sh("docker network disconnect phoenix-backend phoenix-api")),
    ("S7 Web config drift (latent fault)", "web",
     lambda: sh("sed 's/listen 8080;/listen 8080 BROKEN;/' baseline/web/default.conf > runtime/web/default.conf.tmp"
                " && cat runtime/web/default.conf.tmp > runtime/web/default.conf && rm runtime/web/default.conf.tmp")),
    ("S8 Bad config deployed + web restarted", "web",
     lambda: sh("sed 's/listen 8080;/listen 8080 BROKEN;/' baseline/web/default.conf > /tmp/bad.conf"
                " && docker stop -t 1 phoenix-web && cat /tmp/bad.conf > runtime/web/default.conf"
                " && docker start phoenix-web")),
    ("S9 API container deleted (docker rm -f)", "api", lambda: sh("docker rm -f phoenix-api")),
]


def alertmanager_scenario():
    """S10: Prometheus/Alertmanager path - POST a real Alertmanager v4 payload."""
    sh("docker stop -t 1 phoenix-db")
    t0 = time.time()
    payload = {"version": "4", "status": "firing", "receiver": "phoenix-responder", "alerts": [{
        "status": "firing", "labels": {"alertname": "ServiceProbeFailed", "service": "db", "severity": "critical"},
        "annotations": {"summary": "db probe failing"},
        "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0))}]}
    return requests.post(f"{R}/alerts", json=payload, timeout=5).json()


def main():
    results = []
    for name, svc, inject in SCENARIOS:
        assert healthy_all(), "stack not healthy before scenario"
        time.sleep(3)
        before = known()
        t0 = time.time()
        out = inject()
        inc = wait_for_incident(before, svc)
        wall = time.time() - t0
        row = {"scenario": name, "service": svc, "injected_rc": out.returncode if hasattr(out, "returncode") else 0}
        if inc:
            row.update(id=inc["id"], source=inc["source"], cause=inc["diagnosis"]["cause"], state=inc["state"],
                       actions=[f"{a['name']} ({'ok' if a['ok'] else 'fail'})" for a in inc["actions"]],
                       mttd=inc["metrics"]["mttd_seconds"], mttr=inc["metrics"]["mttr_seconds"],
                       downtime=inc["metrics"]["downtime_seconds"], wall_clock=round(wall, 1), notes=inc["notes"])
        else:
            row.update(state="NO INCIDENT", wall_clock=round(wall, 1))
        results.append(row)
        print(json.dumps(row), flush=True)

    assert healthy_all()
    time.sleep(3)
    before = known()
    resp = alertmanager_scenario()
    inc = wait_for_incident(before, "db")
    results.append({"scenario": "S10 Alertmanager webhook (db down)", "service": "db", "webhook_response": resp,
                    "id": inc and inc["id"], "source": inc and inc["source"], "cause": inc and inc["diagnosis"]["cause"],
                    "state": inc and inc["state"], "actions": inc and [a["name"] for a in inc["actions"]],
                    "mttd": inc and inc["metrics"]["mttd_seconds"], "mttr": inc and inc["metrics"]["mttr_seconds"],
                    "downtime": inc and inc["metrics"]["downtime_seconds"]})
    print(json.dumps(results[-1]), flush=True)
    json.dump(results, open("results.json", "w"), indent=2)
    ok = sum(1 for r in results if r.get("state") == "resolved")
    print(f"\n{ok}/{len(results)} scenarios auto-recovered")
    sys.exit(0 if ok == len(results) else 1)


if __name__ == "__main__":
    main()
