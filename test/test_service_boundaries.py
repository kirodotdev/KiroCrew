"""Scheduling and Event import nothing from the gateway's side but what is listed here.

``scheduling/`` and ``events/`` are becoming services that only store rows and send events
to an address, so each can later run behind a port of its own. What they still import from
the gateway's side (``dashboard``, ``slack``, ``channel_host``, ``mcp_gateway``) is listed
below with the reason and the step that removes it. A new import fails here; so does a row
nothing imports any more, so the list only shrinks.
"""

from __future__ import annotations

import ast
from pathlib import Path

import kiro_crew

PACKAGE = Path(kiro_crew.__file__).resolve().parent
SERVICES = ("scheduling", "events")
GATEWAY_SIDE = ("dashboard", "slack", "channel_host", "mcp_gateway")

#: (file under the package, module it imports): why, and what removes it.
ALLOWED = {
    ("scheduling/chat_wakes.py", "kiro_crew.channel_host.inbox_worker"): (
        "opens the inbox store it sends to; the inbox port takes it over"
    ),
    ("scheduling/chat_wakes.py", "kiro_crew.channel_host.wake_rights"): (
        "signs the grant and each event at fire; the grant riding in the event ends it"
    ),
    ("scheduling/chat_wakes.py", "kiro_crew.channel_host.boot"): (
        "the state folder its store lives in; a folder given at start"
    ),
    ("scheduling/default_store.py", "kiro_crew.channel_host.boot"): (
        "the state folder the default store lives in; a folder given at start"
    ),
    ("scheduling/chat_wakes.py", "kiro_crew.dashboard.chat_utils_slots"): (
        "the chat's tab and session key, for the policy check at fire; moves to the Receiver"
    ),
    ("scheduling/chat_wakes.py", "kiro_crew.dashboard.slot_persistence.metadata_codec"): (
        "a closed chat's session key, for the same check; moves to the Receiver"
    ),
    ("events/mcp_source.py", "kiro_crew.channel_host.deliver"): (
        "the text an MCP event wake reads; pure helpers move into events"
    ),
    ("events/mcp_source.py", "kiro_crew.mcp_gateway.event_holder"): (
        "the holder's answers and exceptions; sources publish into Event instead"
    ),
    ("events/mcp_server_reads.py", "kiro_crew.mcp_gateway.event_holder"): (
        "the holder's listing exceptions, read where a server is read for the agent"
    ),
    ("events/mcp_server_reads.py", "kiro_crew.mcp_gateway.resource_holder"): (
        "the resource holder's pause exception; sources publish into Event instead"
    ),
    ("events/resource_source.py", "kiro_crew.dashboard.resource_wakes"): (
        "the resource wake's text and timing; pure helpers move into events"
    ),
}


def _module_of(path: Path) -> str:
    parts = path.relative_to(PACKAGE.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _is_module(name: str) -> bool:
    relative = Path(*name.split(".")[1:])
    return (PACKAGE / relative).with_suffix(".py").is_file() or (
        PACKAGE / relative / "__init__.py"
    ).is_file()


def _imports(path: Path) -> set[str]:
    here = _module_of(path)
    package = here if path.name == "__init__.py" else here.rpartition(".")[0]
    return _imports_in(path.read_text(encoding="utf-8"), package)


def _imports_in(source: str, package: str) -> set[str]:
    """Every ``kiro_crew`` module *source*, a module of *package*, imports, at any depth of
    the file, a name taken from a package counted as its submodule when it is one."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                module = f"{base}.{node.module}" if node.module else base
            else:
                module = node.module or ""
            for alias in node.names:
                name = f"{module}.{alias.name}"
                found.add(name if _is_module(name) else module)
    return {name for name in found if name == "kiro_crew" or name.startswith("kiro_crew.")}


def _gateway_side(module: str) -> bool:
    return any(
        module == f"kiro_crew.{p}" or module.startswith(f"kiro_crew.{p}.") for p in GATEWAY_SIDE
    )


def _found() -> set[tuple[str, str]]:
    rows = set()
    for service in SERVICES:
        for path in sorted((PACKAGE / service).rglob("*.py")):
            rel = path.relative_to(PACKAGE).as_posix()
            rows.update((rel, module) for module in _imports(path) if _gateway_side(module))
    return rows


def test_scheduling_and_events_import_only_what_the_list_allows() -> None:
    extra = sorted(_found() - set(ALLOWED))
    assert extra == [], (
        "scheduling/ or events/ imports more of the gateway's side; pass what it needs in "
        f"instead of importing it: {extra}"
    )


def test_every_row_of_the_list_is_still_needed() -> None:
    stale = sorted(set(ALLOWED) - _found())
    assert stale == [], f"nothing imports these any more, so remove their rows: {stale}"


def test_the_scan_sees_every_import_form() -> None:
    source = (
        "import os\n"
        "import kiro_crew.dashboard.chat_utils\n"
        "from kiro_crew.channel_host import inbox_worker\n"
        "from kiro_crew.channel_host.boot import STATE_DIRNAME\n"
        "def later():\n"
        "    from kiro_crew.mcp_gateway import event_holder\n"
        "    from ..channel_host import deliver\n"
        "    from . import idle\n"
    )
    assert _imports_in(source, "kiro_crew.scheduling") == {
        "kiro_crew.dashboard.chat_utils",
        # A submodule named from its package, and a name from a module.
        "kiro_crew.channel_host.inbox_worker",
        "kiro_crew.channel_host.boot",
        # Inside a function, and relative.
        "kiro_crew.mcp_gateway.event_holder",
        "kiro_crew.channel_host.deliver",
        "kiro_crew.scheduling.idle",
    }
