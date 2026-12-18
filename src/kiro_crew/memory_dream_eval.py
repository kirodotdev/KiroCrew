"""Owner labels for Dreaming proposals, and the precision they give per proposal kind.

Dreaming (:mod:`kiro_crew.memory_dream`) lists proposals by kind. The shadow report
replays what followed each one (a later recall or re-teach of a row it would
change); this module adds the second check, a person's verdict on a sample.
``kirocrew memory dream label`` draws up to *n* open proposals of each kind that
carry no label yet, the owner marks each ``agree`` or ``disagree``, and the
precision of a kind is ``agree / (agree + disagree)``.

Labels are kept per store in ``<data home>/usage/dream-labels/<store>.json``, a
file only the owner can read; writes hold a lock file beside it. Labels never go
in the store: the CLI must not write a store the gateway has open. Each label
holds the proposal's id (:func:`proposal_id`), kind, verdict and time, never row
text, at most :data:`LABELS_CAP` of them (the oldest go first). A label outlives the
proposal it judged, so a kind's precision keeps counting after its proposals roll
off the list.

Kinds are plain names: a kind this build does not list (one a newer Dreaming
writes) is drawn, labelled and scored like any other.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

logger = logging.getLogger(__name__)

AGREE: Final = "agree"
DISAGREE: Final = "disagree"
VERDICTS: Final = (AGREE, DISAGREE)
LABELS_CAP: Final = 5_000
PER_KIND_DEFAULT: Final = 10
_DIR_NAME: Final = "dream-labels"


def labels_path(usage_dir: Path, store: str) -> Path:
    """The label file of *store* under the data home's ``usage`` directory."""
    return usage_dir / _DIR_NAME / f"{store}.json"


def proposal_id(entry: Mapping) -> str:
    """A stable id hashing kind, sorted keys and changes, and text when present.

    Run-independent, so the same recommendation listed again keeps its label.
    """
    content = {
        "kind": str(entry.get("kind") or ""),
        "keys": sorted(str(k) for k in entry.get("keys") or ()),
        "changes": sorted(str(k) for k in entry.get("changes") or ()),
    }
    if "text" in entry:
        content["text"] = entry["text"]
    raw = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def read_labels(path: Path) -> dict[str, dict]:
    """``{proposal id: label}`` from *path*; ``{}`` when missing or unreadable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, dict] = {}
    for item in raw.get("labels") or () if isinstance(raw, dict) else ():
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item.get("label") in VERDICTS
            and isinstance(item.get("kind"), str)
        ):
            out[item["id"]] = item
    return out


def _read_labels_for_update(path: Path) -> list:
    """The stored label rows of *path*, as stored, for a rewrite.

    ``[]`` only when the file is missing. Any other read error propagates, and a
    file that does not parse or whose root is not an object with a ``labels`` list
    raises ``ValueError`` naming it, so the rewrite is abandoned and the file kept.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"label file {path} does not parse ({exc}); not overwriting it") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("labels"), list):
        raise ValueError(f"label file {path} is not a labels list; not overwriting it")
    return list(raw["labels"])


def write_labels(
    path: Path, marks: Iterable[tuple[Mapping, str]], now: datetime | None = None
) -> int:
    """Store a verdict for each ``(proposal, verdict)`` in *marks*; returns how many.

    A new verdict for a proposal replaces its old one. Past :data:`LABELS_CAP` the
    oldest labels are dropped. Raises ``ValueError`` on a verdict outside
    :data:`VERDICTS`, before anything is written. A label file that cannot be read
    or parsed raises (``OSError`` / ``ValueError``) and is left as it is; rows this
    build does not understand are kept as stored.
    """
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.owner_only_files import mkdirs_owner_only
    from kiro_crew.platform_lock_compat import file_lock, open_lock_file

    stamp = (now or datetime.now(timezone.utc)).isoformat()
    fresh = []
    for entry, verdict in marks:
        if verdict not in VERDICTS:
            raise ValueError(f"a label is agree or disagree, not {verdict!r}")
        fresh.append(
            {
                "id": proposal_id(entry),
                "kind": str(entry.get("kind")),
                "label": verdict,
                "at": stamp,
            }
        )
    if not fresh:
        return 0
    if not path.parent.exists():
        mkdirs_owner_only(path.parent)
    with open_lock_file(path.with_name(path.name + ".lock")) as fd, file_lock(fd):
        # The same proposal marked twice in one call keeps only its last verdict.
        latest = {item["id"]: item for item in fresh}
        rows = [
            row
            for row in _read_labels_for_update(path)
            if not (
                isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] in latest
            )
        ]
        rows.extend(latest.values())
        rows.sort(key=lambda item: str(item.get("at")) if isinstance(item, dict) else "")
        kept = rows[-LABELS_CAP:]
        atomic_write(path, json.dumps({"labels": kept}, sort_keys=True), mode=0o600)
    return len(fresh)


def draw(
    proposals: Iterable[Mapping],
    labels: Mapping[str, Mapping],
    *,
    per_kind: int = PER_KIND_DEFAULT,
    kind: str | None = None,
    seed: int = 0,
) -> list[Mapping]:
    """Up to *per_kind* unlabelled proposals of each kind (or only *kind*), drawn at
    random with *seed*, kinds in name order. The same list, labels and seed give the
    same draw, so an interrupted session resumes where it stopped."""
    by_kind: dict[str, list[Mapping]] = {}
    for entry in proposals:
        name = str(entry.get("kind") or "")
        if not name or (kind is not None and name != kind):
            continue
        if proposal_id(entry) not in labels:
            by_kind.setdefault(name, []).append(entry)
    picked: list[Mapping] = []
    for name in sorted(by_kind):
        pool = by_kind[name]
        rng = random.Random(f"{seed}:{name}")
        picked.extend(rng.sample(pool, min(per_kind, len(pool))))
    return picked


def precision(labels: Iterable[Mapping]) -> dict[str, dict]:
    """``{kind: {agree, disagree, precision}}``; precision is ``None`` with no label."""
    out: dict[str, dict] = {}
    for item in labels:
        tally = out.setdefault(str(item.get("kind")), {AGREE: 0, DISAGREE: 0})
        if item.get("label") in VERDICTS:
            tally[str(item["label"])] += 1
    for tally in out.values():
        total = tally[AGREE] + tally[DISAGREE]
        tally["precision"] = round(tally[AGREE] / total, 4) if total else None
    return out
