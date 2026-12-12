"""Turn bench results into the per-phase split, the text table and the compare view."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import phases

#: Phases shown in the table; the JSON keeps every phase.
TABLE_PHASES = 6


def phase_split(raw: Path, res: dict[str, Any]) -> dict[str, Any]:
    """Each phase's share of the GIL samples, as CPU-seconds per unit."""
    total, counts, leaves = phases.fold(raw)
    if not total:
        return {"phases": {}, "samples": 0}
    cpu = res.get("scenario_cpu_s") or 0.0
    units = max(res.get("units") or 1, 1)
    split = {
        name: {
            "share": round(n / total, 4),
            "cpu_per_unit_s": round(cpu * n / total / units, 4),
        }
        for name, n in sorted(counts.items(), key=lambda kv: -kv[1])
    }
    return {
        "phases": split,
        "samples": total,
        "top_frames": [[f, round(n / total, 4)] for f, n in leaves],
    }


def progress_line(name: str, res: dict[str, Any]) -> str:
    if "skipped" in res:
        return f"{name}: skipped ({res['skipped']})"
    note = f" [{res['note']}]" if res.get("note") else ""
    return (
        f"{name}: {res.get('cpu_per_unit_s')} CPU-s/unit over {res.get('units')} units, "
        f"wall {res.get('wall_s')} s, loop stall {res.get('loop_max_stall_s')} s, "
        f"errors {res.get('errors', res.get('spawn_errors', 0))}{note}"
    )


def _fmt(v: Any, width: int = 7) -> str:
    if v is None:
        return "-".rjust(width)
    if isinstance(v, float):
        return f"{v:.3f}".rjust(width)
    return str(v).rjust(width)


def table(doc: dict[str, Any]) -> str:
    meta = doc["meta"]
    lines = [
        f"rf-bench {meta['sha']}  host {meta['host']} ({meta['cpus']} cpu)  boot {meta.get('boot_s')} s"
        f" / {meta.get('boot_cpu_s')} CPU-s  total {meta.get('total_s')} s",
        f"{'scenario':<16}{'units':>6}{'cpu/u':>8}{'+close':>8}{'wall':>8}{'p50':>8}{'p95':>8}{'stall':>8}{'err':>5}",
    ]
    for name, r in doc["scenarios"].items():
        if "skipped" in r:
            lines.append(f"{name:<16} skipped: {r['skipped']}")
            continue
        p50 = r.get("unit_wall_p50_s", r.get("person_ttft_s"))
        p95 = r.get("unit_wall_p95_s", r.get("person_wall_s"))
        err = r.get("errors", r.get("spawn_errors", 0))
        lines.append(
            f"{name:<16}{_fmt(r.get('units'), 6)}{_fmt(r.get('cpu_per_unit_s'), 8)}"
            f"{_fmt(r.get('cpu_per_unit_with_close_s'), 8)}{_fmt(r.get('wall_s'), 8)}"
            f"{_fmt(p50, 8)}{_fmt(p95, 8)}{_fmt(r.get('loop_max_stall_s'), 8)}{_fmt(err, 5)}"
        )
    lines.append("phases, CPU-s per unit (share of GIL samples):")
    for name, r in doc["scenarios"].items():
        top = list((r.get("phases") or {}).items())[:TABLE_PHASES]
        if top:
            cells = "  ".join(
                f"{p} {v['cpu_per_unit_s']:.3f} ({100 * v['share']:.0f}%)" for p, v in top
            )
            lines.append(f"  {name:<14}{cells}")
    return "\n".join(lines)


def _delta(old: float | None, new: float | None) -> str:
    if old is None or new is None:
        return "-"
    pct = f" ({100 * (new - old) / old:+.0f}%)" if old else ""
    return f"{old:.3f} -> {new:.3f}{pct}"


def compare(old: dict[str, Any], new: dict[str, Any]) -> str:
    lines = [f"compare {old['meta']['sha']} -> {new['meta']['sha']} (CPU-s per unit)"]
    for name, r in new["scenarios"].items():
        o = old["scenarios"].get(name)
        if not o or "skipped" in r or "skipped" in o:
            continue
        lines.append(
            f"{name:<16} total {_delta(o.get('cpu_per_unit_s'), r.get('cpu_per_unit_s'))}"
            f"  stall {_delta(o.get('loop_max_stall_s'), r.get('loop_max_stall_s'))}"
        )
        op, np_ = o.get("phases") or {}, r.get("phases") or {}
        for p in sorted(
            set(op) | set(np_), key=lambda k: -(np_.get(k) or op.get(k))["cpu_per_unit_s"]
        ):
            a = (op.get(p) or {}).get("cpu_per_unit_s")
            b = (np_.get(p) or {}).get("cpu_per_unit_s")
            if max(a or 0, b or 0) >= 0.005:
                lines.append(f"    {p:<22}{_delta(a or 0.0, b or 0.0)}")
    return "\n".join(lines)
