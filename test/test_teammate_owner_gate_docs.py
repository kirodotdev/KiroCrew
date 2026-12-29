"""Routes documented "Owner dashboard only" admit an admitted Shared Crew teammate.

The owner gate (``is_owner_dashboard_request``) admits the dashboard owner and a Shared
Crew teammate on every route ``is_owner_only_for_teammates`` does not list. The MCP
server write is on the owner gate, so its comment says so; the decision-seam consent
write, the deny rule scope write and the Terminal stay withheld. The header of
``route_access.py`` defines both terms its entries use.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import owner_identity, route_access
from kiro_crew.dashboard.handlers import source_providers
from kiro_crew.shared_crew import teammate_access

OWNER = "U0OWNER"

OWNER_GATE_WRITES = (
    ("PUT", "/api/mcp/servers/example"),
    ("DELETE", "/api/mcp/servers/example"),
)
WITHHELD = (
    ("PUT", "/api/decisions/consent"),
    ("POST", "/api/terminal/example"),
    ("PATCH", "/api/security/denied-commands/scope"),
)


def _request(method: str, path: str, *, user: str = OWNER):
    app = {"state": SimpleNamespace(owner_id=OWNER)}
    request = make_mocked_request(method, path, app=app)
    request["app"] = ""
    request["user"] = user
    return request


def _force_teammate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one condition under test: a teammate, not the host owner."""
    monkeypatch.setattr(teammate_access, "is_shared_crew_teammate", lambda request: True)
    monkeypatch.setattr(owner_identity, "is_host_owner_dashboard_request", lambda request: False)


@pytest.mark.parametrize(("method", "path"), OWNER_GATE_WRITES)
def test_owner_gate_writes_are_not_withheld_from_teammates(method: str, path: str) -> None:
    assert teammate_access.is_owner_only_for_teammates(_request(method, path)) is False


@pytest.mark.parametrize(("method", "path"), OWNER_GATE_WRITES)
def test_owner_gate_admits_a_teammate(
    method: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _force_teammate(monkeypatch)
    assert source_providers.is_owner_dashboard_request(_request(method, path)) is True


@pytest.mark.parametrize(("method", "path"), OWNER_GATE_WRITES)
def test_owner_gate_admits_the_host_owner(method: str, path: str) -> None:
    assert source_providers.is_owner_dashboard_request(_request(method, path)) is True


def test_owner_gate_refuses_another_dashboard_user() -> None:
    request = _request(*OWNER_GATE_WRITES[0], user="U0SOMEONEELSE")
    assert source_providers.is_owner_dashboard_request(request) is False


@pytest.mark.parametrize(("method", "path"), WITHHELD)
def test_an_owner_only_route_stays_withheld_from_a_teammate(
    method: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert teammate_access.is_owner_only_for_teammates(_request(method, path)) is True
    _force_teammate(monkeypatch)
    assert source_providers.is_owner_dashboard_request(_request(method, path)) is False


def _routes_header() -> str:
    """The comment block directly above ``ROUTES`` in ``route_access.py``."""
    source = Path(route_access.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    lineno = next(
        node.lineno
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "ROUTES"
    )
    lines = source.splitlines()[: lineno - 1]
    block: list[str] = []
    for line in reversed(lines):
        if not line.startswith("#"):
            break
        block.append(line.lstrip("# ").rstrip())
    return " ".join(" ".join(reversed(block)).split())


def test_routes_header_defines_both_terms() -> None:
    header = _routes_header()
    owner_gate = header.split('"Owner dashboard only":', 1)
    assert len(owner_gate) == 2, header
    machine = owner_gate[1].split('"Machine owner only":', 1)
    assert len(machine) == 2, header
    assert "so does an admitted Shared Crew teammate" in machine[0]
    assert "is_owner_only_for_teammates" in machine[0]
    assert "teammate is refused" in machine[1]
