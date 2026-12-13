"""Minimal, explicit evidence that Crew invoked the BYO harness adapter.

This is NOT a .pth/bootstrap patch and never changes interpreter startup. The
optional host adapter calls :func:`_record_activation` when it has prepared a
BYO ACP spawn. The marker is weaker than an ACP initialize/session/new proof.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .process_role import is_crew_gateway_process

_GATEWAY_INSTANCE_ID = uuid.uuid4().hex


def _json_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _record_activation() -> bool:
    """Record a *host adapter invocation*, never certify a successful ACP session.

    Fail closed on unknown process role, stale/missing install metadata, or
    symlinked output. No credentials, prompts or session payloads are stored.
    The caller treats telemetry failure as non-fatal to the ACP spawn.
    """
    if not is_crew_gateway_process():
        return False
    runtime_root = Path(__file__).resolve().parent
    bootstrap = _json_object(runtime_root / "_bootstrap_state.json")
    build = str(bootstrap.get("kiro_byo_build") or "")
    home_raw = bootstrap.get("kiro_byo_home")
    if not build or not isinstance(home_raw, str) or not home_raw.strip():
        return False
    home = Path(home_raw)
    if home.is_symlink() or not home.is_dir():
        return False
    data = home / "data"
    if data.is_symlink() or not data.is_dir():
        return False
    state_file = data / "integration.json"
    if state_file.is_symlink():
        return False
    installed = _json_object(state_file)
    if (str(installed.get("kiro_byo_build") or "") != build or
            str(installed.get("kiro_byo_home") or "") != str(home)):
        return False
    try:
        installing_pid = int(installed.get("installed_by_pid") or 0)
    except (TypeError, ValueError):
        return False
    if not installing_pid or installing_pid == os.getpid():
        return False
    marker = data / "activation.json"
    if marker.is_symlink() or (marker.exists() and not marker.is_file()):
        return False
    payload = {
        "evidence_kind": "host_adapter_invoked",
        "pid": os.getpid(),
        "gateway_instance": _GATEWAY_INSTANCE_ID,
        "kiro_byo_build": build,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    fd, candidate = tempfile.mkstemp(prefix=".activation-", suffix=".json", dir=str(data))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
            stream.write("\n")
        if marker.is_symlink():
            return False
        os.replace(candidate, marker)
    finally:
        if os.path.exists(candidate):
            os.unlink(candidate)
    return True
