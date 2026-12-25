"""The people record and the permission store reach nothing but the Slack setup page.

A person's role, name and lines are for the Slack route. Until a turn a Slack
message opened reads them, the only reader is Settings > Messaging Channels > Slack
> Share Slack access, and every other turn is built as if the two files did not
exist.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from aiohttp import web
from source_corpus import iter_statements, parsed_candidates, src_root

from kiro_crew.config.paths import config_dir
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import slack_shared_access
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader
from kiro_crew.slack import people, permission_store

ANA, SAM = "slack:U0ANA00001", "slack:U0SAM00002"

RECORDS = ("kiro_crew.slack.people", "kiro_crew.slack.permission_store")

#: The shared-access routes on main, and the one this feature adds.
ROUTES_ON_MAIN = {
    ("GET", "/api/slack/shared-access"),
    ("PUT", "/api/slack/shared-access"),
    ("POST", "/api/slack/shared-access/users"),
    ("DELETE", "/api/slack/shared-access/users/{user_id}"),
}
NEW_ROUTE = ("PUT", "/api/slack/shared-access/users/{user_id}")


def _may_import(rel: Path) -> bool:
    return rel.parts[:2] == ("kiro_crew", "slack") or rel == Path(
        "kiro_crew/dashboard/slack_shared_access.py"
    )


def _imported_modules(rel: Path, tree: ast.Module) -> set[str]:
    """Every module *tree* imports, as a dotted name from the top package."""
    package = list(rel.with_suffix("").parts[:-1])
    found: set[str] = set()
    for node in iter_statements(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *(node.module.split(".") if node.module else [])])
            found.add(module)
            # ``from kiro_crew.slack import people`` names the module as an alias.
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


def _names_a_record(modules: set[str]) -> bool:
    return any(
        name == record or name.startswith(record + ".") for name in modules for record in RECORDS
    )


def _importers_outside_the_slack_route() -> list[str]:
    root = src_root().parent
    offenders: list[str] = []
    for path, text, tree in parsed_candidates(
        require_all=("slack",), require_any=("people", "permission_store")
    ):
        rel = path.relative_to(root)
        if _may_import(rel):
            continue
        # A module named in a string reaches it too (importlib, a lazy loader).
        if _names_a_record(_imported_modules(rel, tree)) or any(r in text for r in RECORDS):
            offenders.append(rel.as_posix())
    return offenders


def _set_ana_and_sam() -> None:
    assert people.set_role(ANA, "member", first_name="Ana") == people.OK
    assert people.set_role(SAM, "guest", first_name="Sam (docs)") == people.OK
    assert permission_store.set_lines(SAM, ["may ask for PRs in the docs repo"]) == people.OK
    assert permission_store.set_lines("everyone", ["may ask questions about the code"]) == people.OK


def _dashboard_turn_message(tmp_path: Path) -> str:
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    message, _ = builder.build_message(
        "open a PR for the docs fix",
        is_new_session=True,
        session_key="dashboard:boundary",
        channel_id="dashboard",
        user_display_name="Sam (docs)",
    )
    # The minute can turn between two builds; the date line is not what is compared.
    return re.sub(r"\[CURRENT DATE\][^\n]*\n", "", message)


# The two turn builds are compared whole, so the host memory reading a tight
# runner quotes in [RESOURCES] must not change between them.
@pytest.mark.usefixtures("ample_host_resources")
def test_nothing_outside_the_slack_setup_page_reads_the_two_records(tmp_path):
    _set_ana_and_sam()

    # (a) Only the Slack route and the setup page's routes import the two modules.
    assert _importers_outside_the_slack_route() == []

    # (b) The route table gains one route.
    app = web.Application()
    slack_shared_access.register(app)
    registered = {
        (route.method, route.resource.canonical)
        for route in app.router.routes()
        if route.method != "HEAD" and route.resource is not None
    }
    assert registered == ROUTES_ON_MAIN | {NEW_ROUTE}

    # (c) A dashboard chat's turn message is the one built with both files deleted.
    with_records = _dashboard_turn_message(tmp_path)
    for relpath in (people.PEOPLE_RELPATH, permission_store.PERMISSIONS_RELPATH):
        (config_dir() / relpath).unlink()
    assert _dashboard_turn_message(tmp_path) == with_records
    assert "may ask for PRs in the docs repo" not in with_records


def test_the_import_scan_sees_each_way_to_import_a_record():
    """The scan in the boundary test is not blind: each spelling names a record."""
    spellings = {
        "from kiro_crew.slack import people": "kiro_crew/dashboard/handlers/x.py",
        "from kiro_crew.slack import (\n    shared_access,\n    permission_store,\n)": "kiro_crew/x.py",
        "from kiro_crew.slack.people import resolve": "kiro_crew/mcp_tools/x.py",
        "import kiro_crew.slack.permission_store as store": "kiro_crew/x.py",
        "from ..slack import people": "kiro_crew/dashboard/x.py",
        "from ...slack.permission_store import lines_for": "kiro_crew/dashboard/handlers/x.py",
        "def f():\n    from kiro_crew.slack import people": "kiro_crew/x.py",
    }
    for source, rel in spellings.items():
        assert _names_a_record(_imported_modules(Path(rel), ast.parse(source))), source
    harmless = _imported_modules(
        Path("kiro_crew/dashboard/x.py"), ast.parse("from kiro_crew.slack import shared_access")
    )
    assert not _names_a_record(harmless)
    assert _may_import(Path("kiro_crew/slack/turn_requester.py"))
    assert _may_import(Path("kiro_crew/dashboard/slack_shared_access.py"))
    assert not _may_import(Path("kiro_crew/dashboard/shared_turn.py"))
