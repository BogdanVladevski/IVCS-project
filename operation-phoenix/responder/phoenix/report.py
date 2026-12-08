"""Post-incident reports: one JSON (machine-readable) and one Markdown
(human-readable, blameless post-mortem format) file per incident."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from .models import Incident


def _ts(t: float | None) -> str:
    return "-" if t is None else datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _secs(v: float | None) -> str:
    return "-" if v is None else f"{v:.1f} s"


def write(inc: Incident, directory: str) -> tuple[str, str]:
    os.makedirs(directory, exist_ok=True)
    base = os.path.join(directory, inc.id)
    with open(base + ".json", "w", encoding="utf-8") as fh:
        json.dump(inc.to_dict(), fh, indent=2, default=str)

    d = inc.diagnosis
    lines = [
        f"# Post-incident report {inc.id}",
        "",
        f"**Service:** `{inc.service}`  ",
        f"**Outcome:** {inc.state.value.upper()}  ",
        f"**Detected by:** {inc.source}  ",
        f"**Root cause:** {d.cause.value if d else 'unknown'}: {d.summary if d else '-'}",
        "",
        "## Reliability metrics",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| First failing signal | {_ts(inc.first_seen)} |",
        f"| Detected | {_ts(inc.detected_at)} |",
        f"| Recovery action completed | {_ts(inc.recovered_at)} |",
        f"| Verified healthy | {_ts(inc.verified_at)} |",
        f"| Time to detect (MTTD) | {_secs(inc.mttd)} |",
        f"| Time to recover (MTTR) | {_secs(inc.mttr)} |",
        f"| Total user-facing downtime | {_secs(inc.downtime)}{' (latent fault caught before it caused an outage)' if inc.latent else ''} |",
        f"| Recovery attempts | {inc.attempts} |",
        "",
        "## Recovery actions",
        "",
        "| # | Action | Result | Detail |",
        "|---|---|---|---|",
    ]
    for i, a in enumerate(inc.actions, 1):
        lines.append(f"| {i} | `{a.name}` | {'ok' if a.ok else 'FAILED'} | {a.detail} |")
    lines += ["", "## Verification", ""]
    for v in inc.verification:
        lines.append(f"- {_ts(v['t'])}: `{v['service']}` {'PASS' if v['ok'] else 'FAIL'} ({v['detail']})")
    lines += ["", "## Timeline", ""]
    for e in inc.timeline:
        lines.append(f"- {_ts(e['t'])}: {e['event']}")
    if d:
        ev = {k: v for k, v in d.evidence.items() if k != "log_tail"}
        lines += ["", "## Diagnostic evidence", "", "```json", json.dumps(ev, indent=2, default=str), "```"]
        if d.evidence.get("log_tail"):
            lines += ["", "Last container log lines:", "", "```", d.evidence["log_tail"].strip()[-1500:], "```"]
    if inc.notes:
        lines += ["", "## Notes and follow-ups", ""] + [f"- {n}" for n in inc.notes]
    with open(base + ".md", "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return base + ".json", base + ".md"
