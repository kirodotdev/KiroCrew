"""Best-effort, narrowly scoped evidence of a BYO ACP response from Crew's child.

This is *not* an approval, a model-quality result, or proof that a Bot/Worker
accepted a session. It is emitted only after a successful initialize followed
by session/new in the installed Python-runtime path. Fail closed when the
Gateway parent, installed runtime fingerprint or user-data binding is unknown.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from .bootstrap_patch import _json_object

EVIDENCE_KIND = "crew_child_acp_session_response_emitted_v1"


def record_session_response() -> bool:
    """Publish protocol progress without changing the ACP response or spawn path."""
    try:
        runtime_root = Path(__file__).resolve().parent
        bootstrap_file = runtime_root / "_bootstrap_state.json"
        if bootstrap_file.is_symlink():
            return False
        bootstrap = _json_object(bootstrap_file)
        home_value = bootstrap.get("kiro_byo_home")
        build = bootstrap.get("kiro_byo_build")
        if not isinstance(home_value, str) or not home_value.strip() or not isinstance(build, str) or not build:
            return False
        home = Path(home_value)
        if home.is_symlink() or not home.is_dir():
            return False
        bound_home = os.environ.get("KIRO_BYO_HOME")
        if not bound_home or Path(bound_home).resolve() != home.resolve():
            return False
        data = home / "data"
        if data.is_symlink() or not data.is_dir():
            return False
        for filename in ("integration.json", "activation.json"):
            if (data / filename).is_symlink():
                return False
        installed = _json_object(data / "integration.json")
        activation = _json_object(data / "activation.json")
        if (installed.get("kiro_byo_build") != build or installed.get("kiro_byo_home") != home_value or
                activation.get("evidence_kind") != "host_adapter_invoked" or
                activation.get("kiro_byo_build") != build):
            return False
        gateway_pid = int(activation.get("pid") or 0)
        gateway_instance = activation.get("gateway_instance")
        if not isinstance(gateway_instance, str) or len(gateway_instance) != 32:
            return False
        installing_pid = int(installed.get("installed_by_pid") or 0)
        if gateway_pid <= 0 or gateway_pid != os.getppid() or gateway_pid == installing_pid:
            return False
        target = data / "acp_session_evidence.json"
        if target.is_symlink() or (target.exists() and not target.is_file()):
            return False
        payload: dict[str, Any] = {
            "evidence_kind": EVIDENCE_KIND,
            "kiro_byo_build": build,
            "gateway_pid": gateway_pid,
            "gateway_instance": gateway_instance,
            "acp_child_pid": os.getpid(),
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "scope": "initialize_and_session_new_response_emitted",
        }
        fd, temp = tempfile.mkstemp(prefix=".acp-session-", suffix=".json", dir=str(data))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(payload, output, ensure_ascii=False)
                output.write("\n")
            if target.is_symlink():
                return False
            os.replace(temp, target)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        return True
    except (OSError, ValueError, TypeError, RuntimeError):
        return False


def evidence_for_current_gateway(evidence: dict[str, Any], activation: dict[str, Any],
                                 build: str, *, gateway_pid: int, installed_by_pid: int) -> bool:
    """Check the observed handshake belongs to this installed Gateway process.

    This verifies local provenance, not receipt/acceptance by Crew. The UI must
    NOT promote this observation to 'actual engine verified' on its own.
    """
    if not build or gateway_pid <= 0 or gateway_pid == installed_by_pid:
        return False
    if activation.get("evidence_kind") != "host_adapter_invoked":
        return False
    if evidence.get("evidence_kind") != EVIDENCE_KIND:
        return False
    if evidence.get("scope") != "initialize_and_session_new_response_emitted":
        return False
    if evidence.get("kiro_byo_build") != build or activation.get("kiro_byo_build") != build:
        return False
    instance = activation.get("gateway_instance")
    if (not isinstance(instance, str) or len(instance) != 32 or
            evidence.get("gateway_instance") != instance):
        return False
    try:
        if (int(activation.get("pid")) != gateway_pid or
                int(evidence.get("gateway_pid")) != gateway_pid or
                int(evidence.get("acp_child_pid")) <= 0):
            return False
        when = datetime.fromisoformat(str(evidence.get("recorded_at")))
        if when.tzinfo is None:
            return False
        age = (datetime.now(timezone.utc) - when.astimezone(timezone.utc)).total_seconds()
        return 0 <= age <= 1200  # stale evidence must not linger across sessions
    except (ValueError, TypeError, OverflowError):
        return False


# Crew-side confirmation, deliberately stronger than the child response marker.
# Called ONLY by the installed KiroByoHarness after Crew accepted session/new
# or session/load, verified the active BYO mode, and constructed its handle.
HOST_ACCEPTANCE_KIND = "crew_host_acp_session_accepted_v1"

# Process-local acknowledgement is the primary signal when the App's API and
# Crew's ACP runtime share the Gateway interpreter. The on-disk marker remains
# useful for diagnosis, but a blocked write must not erase a real accepted
# session. This module is imported by both the harness and the App backend.
_HOST_ACCEPTED_IN_PROCESS: dict[str, Any] = {}


def host_acceptance_in_current_gateway(
    activation: dict[str, Any], build: str, *, gateway_pid: int,
    installed_by_pid: int,
) -> bool:
    """Read host-only acceptance from this interpreter; never infer from turns."""
    from .process_role import is_crew_gateway_process
    return bool(
        is_crew_gateway_process()
        and os.getpid() == gateway_pid
        and host_acceptance_for_current_gateway(
            _HOST_ACCEPTED_IN_PROCESS, activation, build,
            gateway_pid=gateway_pid, installed_by_pid=installed_by_pid,
        )
    )


def record_host_session_acceptance() -> bool:
    """Record a host-observed BYO ACP session; never store credentials or prompts.

    This is host acceptance, NOT proof of a model response, Bot permissions,
    or Worker execution.  Refuse if invoked in the child or a different Crew
    Gateway process. The accepted session is tied to this installed build.
    """
    try:
        runtime_root = Path(__file__).resolve().parent
        bootstrap_file = runtime_root / "_bootstrap_state.json"
        if bootstrap_file.is_symlink():
            return False
        bootstrap = _json_object(bootstrap_file)
        home_value = bootstrap.get("kiro_byo_home")
        build = bootstrap.get("kiro_byo_build")
        if not isinstance(home_value, str) or not home_value or not isinstance(build, str) or not build:
            return False
        home = Path(home_value)
        if home.is_symlink() or not home.is_dir():
            return False
        data = home / "data"
        if data.is_symlink() or not data.is_dir():
            return False
        for filename in ("integration.json", "activation.json"):
            if (data / filename).is_symlink():
                return False
        installed = _json_object(data / "integration.json")
        activation = _json_object(data / "activation.json")
        if (installed.get("kiro_byo_home") != home_value
                or installed.get("kiro_byo_build") != build
                or activation.get("kiro_byo_build") != build
                or activation.get("evidence_kind") != "host_adapter_invoked"):
            return False
        gateway_pid = int(activation.get("pid") or 0)
        gateway_instance = activation.get("gateway_instance")
        installed_by_pid = int(installed.get("installed_by_pid") or 0)
        if (gateway_pid <= 0 or gateway_pid == installed_by_pid or gateway_pid != os.getpid()
                or not isinstance(gateway_instance, str) or len(gateway_instance) != 32):
            return False
        target = data / "acp_host_acceptance.json"
        if target.is_symlink() or (target.exists() and not target.is_file()):
            return False
        payload: dict[str, Any] = {
            "evidence_kind": HOST_ACCEPTANCE_KIND,
            "kiro_byo_build": build,
            "gateway_pid": gateway_pid,
            "gateway_instance": gateway_instance,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "scope": "host_accepted_byo_acp_session_handle",
        }
        # The Crew harness runs after session/new or session/load was accepted,
        # mode identity was checked, and a usable session handle exists. Record
        # that in the Gateway's own address space before optional disk I/O.
        # This avoids a permanently false Dashboard caused by Windows file
        # permission errors or transient antivirus locks on the marker.
        global _HOST_ACCEPTED_IN_PROCESS
        _HOST_ACCEPTED_IN_PROCESS = payload
        fd, temp = tempfile.mkstemp(prefix=".acp-host-", suffix=".json", dir=str(data))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(payload, output, ensure_ascii=False)
                output.write("\n")
            if target.is_symlink():
                return False
            os.replace(temp, target)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        return True
    except (OSError, ValueError, TypeError, RuntimeError):
        return False


def host_acceptance_for_current_gateway(
    evidence: dict[str, Any], activation: dict[str, Any], build: str,
    *, gateway_pid: int, installed_by_pid: int,
) -> bool:
    """Require current Gateway instance/build; accepted proof survives idle time."""
    if not build or gateway_pid <= 0 or gateway_pid == installed_by_pid:
        return False
    if (activation.get("evidence_kind") != "host_adapter_invoked"
            or evidence.get("evidence_kind") != HOST_ACCEPTANCE_KIND
            or evidence.get("scope") != "host_accepted_byo_acp_session_handle"):
        return False
    if evidence.get("kiro_byo_build") != build or activation.get("kiro_byo_build") != build:
        return False
    instance = activation.get("gateway_instance")
    if (not isinstance(instance, str) or len(instance) != 32
            or evidence.get("gateway_instance") != instance):
        return False
    try:
        if int(activation.get("pid")) != gateway_pid or int(evidence.get("gateway_pid")) != gateway_pid:
            return False
        when = datetime.fromisoformat(str(evidence.get("recorded_at")))
        if when.tzinfo is None:
            return False
        age = (datetime.now(timezone.utc) - when.astimezone(timezone.utc)).total_seconds()
        # The random Gateway instance ID already expires proof on restart.
        # Do not downgrade an idle but previously accepted session after 20m.
        return age >= 0
    except (ValueError, TypeError, OverflowError):
        return False
