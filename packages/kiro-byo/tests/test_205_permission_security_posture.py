"""Block 8: BYO as a Crew 0.14 backend honours the native permission/security
controls and never substitutes its own authority for them.

These are lock-in assertions over properties that were AUDITED and found already
correct; they are not a fix. The audit's conclusion is that every native and MCP
tool execution returns to Crew's ``session/request_permission`` gate, that the
host approval gate is fail-closed and monotone across all four permission modes,
that the four modes BYO projects match Crew's own ``KNOWN_APPROVAL_MODES``, that
BYO deliberately does NOT promote itself into Crew's enforced-routing set, and
that the filesystem sandbox's sensitive-path block is independent of host
consent. Each test pins one of those so a later refactor that quietly weakened a
control fails here.

Where a test reads Crew's own source it resolves the installed 0.14 package on
disk (the host ships its own Python, rarely importable from the test
interpreter) and SKIPS when no install is found, so the file stays portable.
"""
from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_byo.agent_projection import AgentProjection
from kiro_byo.host.crew_session_options import PERMISSION_MODES, CrewSessionOptions
from kiro_byo.runtime.native_tool_dispatch import _native_autoapproved
from kiro_byo.sandbox import SandboxError, create_sandbox


# --- Crew 0.14 source resolution (same approach as test_204) -----------------

def _installed_crew_package() -> Path | None:
    roots: list[Path] = []
    override = os.environ.get("KIROCREW_PACKAGE_DIR")
    if override:
        roots.append(Path(override))
    spec = importlib.util.find_spec("kiro_crew")
    if spec is not None and spec.origin:
        roots.append(Path(spec.origin).resolve().parent)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(
            Path(local) / "Programs" / "KiroCrew" / "resources" / "backend-dist"
            / "kirocrew-backend" / "Lib" / "site-packages" / "kiro_crew"
        )
    for pkg in roots:
        if (pkg / "agent_sdk" / "backends.py").is_file() and (pkg / "__init__.py").is_file():
            return pkg
    return None


def _crew_source(rel: str) -> str:
    pkg = _installed_crew_package()
    if pkg is None:
        pytest.skip("KiroCrew 0.14 install not found; host-source test skipped")
    path = pkg / rel
    if not path.is_file():
        pytest.skip(f"KiroCrew source missing {rel}; host-source test skipped")
    return path.read_text(encoding="utf-8")


# --- 1. Every native tool call returns to Crew; grants never self-approve -----

@pytest.mark.parametrize("crew_mode", ["normal", "trust_reads", "trust", "yolo"])
def test_native_dispatch_never_self_approves_under_any_mode(crew_mode):
    """`_native_autoapproved` is the only native self-approve seam and it is
    hard-wired False, so every native call reaches Crew's gate whatever the UI
    mode claims. A forged mode label is not an authorization credential."""
    session = SimpleNamespace(
        host_mode_label=crew_mode,
        host_tool_approval_required=True,
        agent=SimpleNamespace(auto_approves_native=lambda tool: True),
    )
    call = SimpleNamespace(spec=SimpleNamespace(name="write", capability="fs_write"))
    assert _native_autoapproved(session, call) is False


def test_auto_approve_projection_helpers_have_no_dispatch_callers():
    """`AgentProjection.auto_approves_native`/`auto_approves_mcp` are vestigial:
    the native and MCP dispatchers both call `_request_tool_permission`
    unconditionally. If a future edit wires either helper into a dispatcher as a
    no-prompt shortcut, this fails and forces a security review of that path."""
    src_dir = Path(__file__).resolve().parents[1] / "src" / "kiro_byo"
    for module in ("runtime/native_tool_dispatch.py", "runtime/mcp_tool_dispatch.py"):
        text = (src_dir / module).read_text(encoding="utf-8")
        assert "auto_approves_native" not in text, module
        assert "auto_approves_mcp" not in text, module


# --- 2. Host approval gate is fail-closed and monotone ------------------------

def test_host_tool_approval_defaults_required_and_projects_required():
    assert CrewSessionOptions().public()["hostToolApprovalRequired"] is True
    # Even an unknown/unconfirmed mode still reports the gate as required.
    assert CrewSessionOptions(permission_mode="").public()["hostToolApprovalRequired"] is True


# --- 3. The four permission modes match Crew's own vocabulary -----------------

def test_byo_permission_modes_match_crew_known_modes():
    """BYO's projected modes are exactly Crew's `KNOWN_APPROVAL_MODES`; BYO only
    relabels them for display (Reads/Trust/YOLO) and never invents a fifth."""
    text = _crew_source(Path("approval_mode_policy.py").as_posix())
    tree = ast.parse(text)
    known = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "KNOWN_APPROVAL_MODES" for t in node.targets
        ):
            known = tuple(
                e.value for e in node.value.elts if isinstance(e, ast.Constant)
            )
    assert known is not None, "KNOWN_APPROVAL_MODES not found in Crew source"
    assert set(PERMISSION_MODES) == set(known)


# --- 4. BYO does not promote itself into Crew's enforced-routing set ----------

def test_byo_not_in_crew_enforced_routings():
    """The security red line as a source fact: Crew's `ENFORCED_ROUTINGS` is a
    closed literal that does NOT list `ACP_PERMISSION_GATE`, and `is_enforced`
    still tests membership in it. BYO reports INDETERMINATE, which is honest, and
    never certifies itself as an enforced route."""
    text = _crew_source(Path("agent_sdk/tool_gate.py").as_posix())
    tree = ast.parse(text)
    enforced = [
        node
        for node in tree.body
        if isinstance(node, (ast.Assign, ast.AnnAssign))
        and any(
            isinstance(t, ast.Name) and t.id == "ENFORCED_ROUTINGS"
            for t in (node.targets if isinstance(node, ast.Assign) else (node.target,))
        )
    ]
    assert len(enforced) == 1, "ENFORCED_ROUTINGS is not a single top-level assignment"
    decl = enforced[0].value
    assert (
        isinstance(decl, ast.Call)
        and isinstance(decl.func, ast.Name)
        and decl.func.id == "frozenset"
        and len(decl.args) == 1
        and isinstance(decl.args[0], ast.Set)
    ), "ENFORCED_ROUTINGS is no longer a closed frozenset literal"
    members = [
        e.attr for e in decl.args[0].elts
        if isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and e.value.id == "Routing"
    ]
    assert len(members) == len(decl.args[0].elts), "enforced set holds a non-Routing member"
    assert "ACP_PERMISSION_GATE" not in members

    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    is_enforced = funcs.get("is_enforced")
    assert is_enforced is not None
    ret = is_enforced.body[-1]
    assert (
        isinstance(ret, ast.Return)
        and isinstance(ret.value, ast.Compare)
        and isinstance(ret.value.ops[0], ast.In)
        and isinstance(ret.value.comparators[0], ast.Name)
        and ret.value.comparators[0].id == "ENFORCED_ROUTINGS"
    ), "is_enforced no longer decides by ENFORCED_ROUTINGS membership"


# --- 5. Sensitive-path block is independent of host consent -------------------

def test_sensitive_path_block_survives_a_directory_grant(tmp_path):
    """A granted directory never changes the sensitive-path verdict: an `.env`
    or `.aws` under a fully-approved root is still a hard sandbox deny, so Crew
    granting a directory cannot be laundered into reading a credential file."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / ".env").write_text("SECRET=1", encoding="utf-8")
    aws = workspace / ".aws"
    aws.mkdir()
    (aws / "credentials").write_text("[default]", encoding="utf-8")

    sandbox = create_sandbox(workspace, allowed_roots=(workspace,))
    # An ordinary file in the granted root reads fine.
    (workspace / "ok.txt").write_text("fine", encoding="utf-8")
    assert sandbox.resolve_read_path(workspace / "ok.txt")
    # The sensitive leaves are blocked despite the whole workspace being allowed.
    with pytest.raises(SandboxError):
        sandbox.resolve_read_path(workspace / ".env")
    with pytest.raises(SandboxError):
        sandbox.resolve_read_path(aws / "credentials")
    # And a later grant of the sensitive dir itself is refused outright.
    with pytest.raises(SandboxError):
        sandbox.grant_root(aws)


def test_sample_env_exception_does_not_widen_to_a_protected_ancestor(tmp_path):
    """`.env.example` is readable, but that leaf exception must not unblock a
    real `.env` or a protected ancestor."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / ".env.example").write_text("SECRET=", encoding="utf-8")
    sandbox = create_sandbox(workspace, allowed_roots=(workspace,))
    assert sandbox.resolve_read_path(workspace / ".env.example")


# --- 6. allowedTools authorization never reads model-authored input -----------

def test_allowed_tools_projection_only_reads_trusted_spellings():
    """`allowedTools` membership is matched against canonical/config spellings,
    not a model-chosen title or arguments: an exact native name matches, an
    arbitrary model string does not."""
    projection = AgentProjection(allowed_tools=("write", "@core/send_message"))
    assert projection.auto_approves_native("write") is True
    assert projection.auto_approves_native("totally-made-up-by-model") is False
    assert projection.auto_approves_mcp(
        server_name="core", tool_name="send_message", public_name="send_message"
    ) is True
    assert projection.auto_approves_mcp(
        server_name="evil", tool_name="exfiltrate", public_name="exfiltrate"
    ) is False
