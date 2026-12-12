"""Grow the bench data home to a lived-in size by cloning one closed chat K times.

A start reads parts of the home whose cost grows with how many sessions it holds
(the crew-log session tree, the history index). The test host's home held about
20,000 past sessions; a fresh harness home holds none, so without this the bench
misses that cost entirely. Each clone is the template chat's history file and its
crew-log folder with the session id and slot key replaced, under the folder name
the target tree itself derives (``session_ledger._store_name``).
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path


def _template_dir(home: Path, slot: str) -> Path:
    for d in (home / "crew-log" / "sessions").iterdir():
        log = d / "log.jsonl"
        if not log.is_file():
            continue
        with log.open(encoding="utf-8") as f:
            head = json.loads(f.readline() or "{}")
        if head.get("slot") == slot:
            return d
    raise SystemExit(f"rf-bench: no crew-log folder for template slot {slot}")


def clone(home: Path, slot: str, count: int) -> dict[str, float]:
    """Write ``count`` closed copies of chat ``slot``; returns timing and size."""
    from kiro_crew.session_ledger import _store_name

    t0 = time.monotonic()
    src_dir = _template_dir(home, slot)
    with (src_dir / "log.jsonl").open(encoding="utf-8") as f:
        sid = json.loads(f.readline())["id"]
    hist = home / "sessions" / f"dashboard_{slot}.jsonl"
    hist_text = hist.read_text(encoding="utf-8")
    files = {
        p.relative_to(src_dir): p.read_text(encoding="utf-8", errors="surrogateescape")
        for p in src_dir.rglob("*")
        if p.is_file() and not p.name.startswith(".")
    }
    old_sid, old_slot = json.dumps(sid), json.dumps(slot)
    root = src_dir.parent
    now = time.time()
    for k in range(count):
        new_slot = f"chat-seed{k}-{int(now) - 60 * k}"
        new_sid = f"seed-{k}"
        stamp = now - 3600 - 60 * k

        def swap(text: str) -> str:
            return text.replace(old_sid, json.dumps(new_sid)).replace(
                old_slot, json.dumps(new_slot)
            )

        out = home / "sessions" / f"dashboard_{new_slot}.jsonl"
        out.write_text(swap(hist_text).replace(slot, new_slot), encoding="utf-8")
        os.utime(out, (stamp, stamp))
        d = root / _store_name(new_sid)
        for rel, text in files.items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(swap(text), encoding="utf-8", errors="surrogateescape")
            os.utime(p, (stamp, stamp))
        for dot in src_dir.iterdir():
            if dot.name.startswith(".") and dot.is_file():
                shutil.copy2(dot, d / dot.name)
    return {"seeded": count, "seed_s": round(time.monotonic() - t0, 1)}
