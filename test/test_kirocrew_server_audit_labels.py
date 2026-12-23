"""Every action the Kiro Crew Server writes to its audit log reads as a sentence.

The portal's audit page (``website/src/kiroCrewServer/pages/AuditPage.tsx``) words
each action from its ``ACTION_KEYS`` table and shows any other as the raw name,
so an action added on the server without a row there prints ``lease.start``
to the administrator. The server's actions are read from its source: every string
shaped like an action passed to an ``audit`` call.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from kiro_crew.kirocrew_server.folders import SESSION_ACTIONS

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "kiro_crew" / "kirocrew_server"
AUDIT_PAGE = ROOT / "website" / "src" / "kiroCrewServer" / "pages" / "AuditPage.tsx"
CATALOG = ROOT / "website" / "src" / "i18n" / "locales" / "en.json"

_ACTION_RE = re.compile(
    r"(auth|account|compute_group|member_group|connect|folder|harness_sign_in|lease|metrics_token|pool|member|runner|secret|settings|setup|token)\.[a-z_]+(\.[a-z_]+)*"
)
_ROW_RE = re.compile(r"^\s*'([a-z_.]+)': '(kiroCrewServer\.auditAction\.[a-z_]+)',$", re.M)


def _is_audit(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in ("audit", "_audit")
    return isinstance(node, ast.Name) and node.id in ("audit", "_audit")


def server_actions() -> dict[str, str]:
    """Each action the server audits, with a file that writes it.

    A direct ``audit(...)`` call, or a call that hands ``ctx.audit`` to a helper
    (``call(ctx, ctx.audit, member, "token.create", ...)``).
    """
    found: dict[str, str] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            if not (_is_audit(node.func) or any(_is_audit(arg) for arg in node.args)):
                continue
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    if _ACTION_RE.fullmatch(arg.value):
                        found.setdefault(arg.value, str(path.relative_to(ROOT)))
    # A shared session's rows are its folder actions, renamed (``folders.audit``).
    for action, renamed in SESSION_ACTIONS.items():
        found.setdefault(renamed, found[action])
    return found


def page_rows() -> dict[str, str]:
    source = AUDIT_PAGE.read_text(encoding="utf-8")
    table = source[source.index("export const ACTION_KEYS") :]
    table = table[: table.index("\n}\n")]
    return dict(_ROW_RE.findall(table))


def test_the_scan_reads_the_server_and_the_page() -> None:
    actions = server_actions()
    # One of each shape: a direct call, a handed-over ctx.audit, a dotted action.
    assert actions["runner.work_lost"].endswith("runners.py")
    assert actions["token.create"].endswith("api_account.py")
    assert "lease.hold_set" in actions
    assert len(page_rows()) >= len(actions) > 30


def test_every_action_the_server_writes_has_a_sentence() -> None:
    missing = {a: f for a, f in server_actions().items() if a not in page_rows()}
    assert missing == {}, "add a row to ACTION_KEYS and a catalog sentence for each"


def test_the_page_words_no_action_the_server_never_writes() -> None:
    assert sorted(set(page_rows()) - set(server_actions())) == []


def test_each_sentence_is_in_the_catalog() -> None:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))["kiroCrewServer"]["auditAction"]
    for action, key in page_rows().items():
        name = key.rsplit(".", 1)[1]
        assert name == action.replace(".", "_"), action
        assert catalog.get(name), action
