"""Each runtime value ``kirocrew doctor`` splices into wrapped text is listed here.

``doctor_checks.render._print_wrapped`` breaks lines at spaces, so a path holding a
space (a Documents folder under ``OneDrive - <Org>``, a data home under ``My
Projects``) can be split across two lines unless the call passes it in ``keep=``, and
an operator who copies it gets two fragments. This test reads the text argument of
every call and lists each part that is not a literal: a path, or another span the
operator pastes, that its call keeps whole, or a value that holds no path, with what
it holds instead. A new value fails until it is listed, and a listed path fails once
a call printing it drops ``keep=``. Every other product use of ``textwrap``'s line
wrapping is listed too, with what it wraps, so a second wrapper cannot appear unseen.

A part is a field of an f-string, a side of a ``+`` or a branch of a conditional; any
other expression is one part. The scan cannot see a call made through another name,
or which spans a ``keep=`` holds, so each kept entry names what its call keeps.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterator
from pathlib import PurePath

import pytest
import source_corpus

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_doctor_wrapped_path_sites")

_WRAPPER = "_print_wrapped"
_TEXTWRAP_LINE_BREAKERS = frozenset({"wrap", "fill", "TextWrapper"})

#: ``(file under src/kiro_crew, enclosing function, value or use)``.
_Site = tuple[str, str, str]

#: ``(file under src/kiro_crew, enclosing function, value)``: what its call keeps whole.
_KEPT_WHOLE = {
    ("doctor_checks/access.py", "_doctor_name_grant_platform_scope", "refusal.detail"): (
        "the PowerShell profile, under the Documents folder"
    ),
    ("doctor_checks/access.py", "_doctor_name_grant_platform_scope", "remedy"): (
        "the unset command for an exported which; the which2.sh path it names has no space"
    ),
    (
        "doctor_checks/agents.py",
        "_doctor_agent_auth",
        "for_terminal(kas_bundle.KAS_BUNDLE_SIGN_IN_REMEDY)",
    ): "a pod's sign-in command, which names the pod's data home",
    ("doctor_checks/agents.py", "_doctor_agent_auth", "for_terminal(remedy)"): (
        "a pod's sign-in command, which names the pod's data home"
    ),
    ("doctor_checks/agents.py", "_doctor_agent_auth", "signed_out"): (
        "the kiro-cli sign-in command, which names a bundled copy's path"
    ),
    ("doctor_checks/agents.py", "_doctor_rejected_hooks_dir", "rejected['reason']"): (
        "why the hooks folder is rejected, which can name the home folder"
    ),
    ("doctor_checks/agents.py", "_doctor_rejected_hooks_dir", "rejected['read_from']"): (
        "the default hooks folder"
    ),
    ("doctor_checks/agents.py", "_doctor_unusable_settings", "problem"): (
        "the settings file agents are built from"
    ),
    (
        "doctor_checks/confinement.py",
        "_doctor_coder_agent_env",
        "ssh_auth_sock_consent.coder_agent_env_withheld_text()",
    ): "the ssh-agent consent file, in the data home",
    ("doctor_checks/confinement.py", "_doctor_ssh_agent_forward", "withheld[0][1]"): (
        "the ssh-agent consent file, in the data home"
    ),
    ("doctor_checks/confinement.py", "_doctor_live_target_pointer", "unfit.detail"): (
        "the live-target pointer, its directory and a symlink's target"
    ),
    ("doctor_checks/confinement.py", "_doctor_masked_credential_aliases", "remedy"): (
        "the masked leaf and the data home its find command searches"
    ),
    ("doctor_checks/confinement.py", "_doctor_sandbox_backend", "config_file"): (
        "the data home's config.json"
    ),
    ("doctor_checks/mcp.py", "_doctor_fork_edition_refs", "directory"): "the agents directory",
    ("doctor_checks/mcp.py", "_doctor_fork_edition_refs", "body"): "a request body to paste",
    ("doctor_checks/mcp.py", "_doctor_mcp_share_refused", "store"): "the launch approvals file",
}

#: ``(file under src/kiro_crew, enclosing function, value)``: what it holds instead of a path.
_NO_PATH = {
    ("doctor_checks/access.py", "_doctor_credentials", "vendor"): "MCP server ids",
    ("doctor_checks/access.py", "_doctor_kerberos_ccache", "crew_env.KRB5_KEYRING_REMEDY"): (
        "fixed text, whose kinit command test_krb5_keyring_ccache.py pins on one line"
    ),
    ("doctor_checks/agents.py", "_doctor_agent_auth", "remedy"): (
        "a separately signed-in harness's declared remedy, fixed text"
    ),
    ("doctor_checks/agents.py", "_doctor_agent_auth", "vault_detail"): (
        "the vault identity's name, provider, expiry and verdict"
    ),
    ("doctor_checks/agents.py", "_doctor_agent_auth", "source"): "an entitlement label",
    (
        "doctor_checks/confinement.py",
        "_doctor_sandbox_apparmor",
        "cli_doctor.apparmor.PROFILE_NAME",
    ): "the AppArmor profile name",
    ("doctor_checks/confinement.py", "_doctor_kiro_internal_sandbox", "key"): "a settings key",
    ("doctor_checks/confinement.py", "_doctor_kiro_internal_sandbox", "remedy"): (
        "fixed sentences"
    ),
    ("doctor_checks/confinement.py", "_doctor_kiro_internal_sandbox", "settings_path"): (
        "kiro-cli's settings file, the fixed ~/.kiro/settings/amazon-internal.json"
    ),
    ("doctor_checks/confinement.py", "_doctor_kiro_sandbox_blocks_crew_mcp", "explanation"): (
        "fixed sentences naming that same settings file"
    ),
    (
        "doctor_checks/confinement.py",
        "_doctor_sandbox_backend",
        "cli_doctor.sandbox.remedy_recovery(remedy, kind == 'transient')",
    ): "a fixed sentence",
    ("doctor_checks/confinement.py", "_doctor_sandbox_backend", "guidance"): (
        "a fixed remedy for the kernel's refusal"
    ),
    ("doctor_checks/confinement.py", "_doctor_masked_credential_aliases", "' '.join(reasons)"): (
        "fixed sentences"
    ),
    ("doctor_checks/install.py", "_doctor_data_home_open", "FOREIGN_OWNER_REMEDY"): (
        "fixed text, the move-your-data remedy"
    ),
    ("doctor_checks/mcp.py", "_doctor_fork_edition_refs", "json.dumps(plain[0])"): (
        "an MCP tool ref"
    ),
    (
        "doctor_checks/mcp.py",
        "_doctor_selected_backend_projection",
        "render._safe_display(channel)",
    ): "a harness declaration's channel",
    (
        "doctor_checks/mcp.py",
        "_doctor_selected_backend_projection",
        "render._safe_display(tracking)",
    ): "a harness declaration's tracking note",
    ("doctor_checks/mcp.py", "_doctor_backend_ability_cards", "', '.join(costly)"): (
        "harness labels"
    ),
    ("doctor_checks/mcp.py", "_doctor_mcp_gateway_daemon", "info.owner_pid"): "a process id",
}

#: ``(file under src/kiro_crew, enclosing function, use)``: what that ``textwrap`` use wraps.
_OTHER_LINE_WRAPPERS = {
    ("doctor_checks/render.py", "_print_wrapped", "textwrap.wrap"): (
        "the doctor's wrapper, which keeps each span its caller passes"
    ),
    ("service/inherited_env.py", "dropped_host_env_warning", "textwrap.wrap"): (
        "environment variable names, which hold no spaces"
    ),
    ("cli_grants.py", "_described", "textwrap.wrap"): (
        "a scope notice of a grant request, which is prose and names no path"
    ),
}


def _parts(text: ast.expr) -> Iterator[ast.expr]:
    """The parts of a wrapped text that are not literals."""
    if isinstance(text, ast.Constant):
        return
    if isinstance(text, ast.JoinedStr):
        for field in text.values:
            if isinstance(field, ast.FormattedValue):
                yield field.value
        return
    if isinstance(text, ast.BinOp) and isinstance(text.op, ast.Add):
        yield from _parts(text.left)
        yield from _parts(text.right)
        return
    if isinstance(text, ast.IfExp):
        yield from _parts(text.body)
        yield from _parts(text.orelse)
        return
    yield text


def _scoped_nodes(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    """Every node in *tree* with the name of the innermost function holding it."""
    pending: list[tuple[ast.AST, str]] = [(tree, "<module>")]
    while pending:
        node, scope = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = node.name
        pending.extend((child, scope) for child in ast.iter_child_nodes(node))
        yield node, scope


def _wrapped_values(tree: ast.AST) -> Iterator[tuple[str, str, bool]]:
    """``(enclosing function, value, kept)`` for each non-literal part of a wrapped text."""
    for node, scope in _scoped_nodes(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")) != _WRAPPER:
            continue
        texts = node.args[:1] or [kw.value for kw in node.keywords if kw.arg == "text"]
        kept = len(node.args) > 1 or any(kw.arg == "keep" for kw in node.keywords)
        for text in texts:
            for part in _parts(text):
                yield scope, ast.unparse(part), kept


def _textwrap_line_breaks(tree: ast.AST) -> Iterator[tuple[str, str]]:
    """``(enclosing function, use)`` for each ``textwrap`` call or import that breaks lines."""
    modules = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "textwrap"
    }
    for node, scope in _scoped_nodes(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "textwrap":
            for alias in node.names:
                if alias.name in _TEXTWRAP_LINE_BREAKERS:
                    yield scope, f"from textwrap import {alias.name}"
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _TEXTWRAP_LINE_BREAKERS
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in modules
        ):
            yield scope, f"textwrap.{node.func.attr}"


def _is_product_code(relative: PurePath) -> bool:
    return not (
        relative.parts[0] == "_vendor"
        or "tests" in relative.parts
        or relative.name.startswith("test_")
    )


@functools.lru_cache(maxsize=1)
def _scan() -> tuple[dict[_Site, frozenset[bool]], frozenset[_Site]]:
    """Each wrapped value with whether each call printing it keeps, and each textwrap use."""
    root = source_corpus.src_root()
    values: dict[_Site, set[bool]] = {}
    wrappers: set[_Site] = set()
    with source_corpus.untraced():
        for path, _text, tree in source_corpus.parsed_candidates(
            require_any=(_WRAPPER, "textwrap")
        ):
            relative = path.relative_to(root)
            if not _is_product_code(relative):
                continue
            name = relative.as_posix()
            for scope, value, kept in _wrapped_values(tree):
                values.setdefault((name, scope, value), set()).add(kept)
            wrappers |= {(name, scope, use) for scope, use in _textwrap_line_breaks(tree)}
    return {key: frozenset(kept) for key, kept in values.items()}, frozenset(wrappers)


def test_every_value_in_wrapped_doctor_text_is_listed() -> None:
    values, wrappers = _scan()
    assert not _KEPT_WHOLE.keys() & _NO_PATH.keys()
    listed = _KEPT_WHOLE.keys() | _NO_PATH.keys()
    unlisted = sorted(values.keys() - listed)
    stale = sorted(listed - values.keys())
    unkept = sorted(key for key in _KEPT_WHOLE.keys() & values.keys() if False in values[key])
    assert not unlisted, (
        "pass each path these print in keep=, then list it in _KEPT_WHOLE, or list a "
        f"value that holds no path in _NO_PATH with what it holds: {unlisted}"
    )
    assert not stale, f"drop these from the lists: {stale}"
    assert not unkept, f"a call printing these lost its keep=: {unkept}"
    new_wrappers = sorted(wrappers - set(_OTHER_LINE_WRAPPERS))
    gone_wrappers = sorted(set(_OTHER_LINE_WRAPPERS) - wrappers)
    assert not new_wrappers, (
        "wrap doctor text with render._print_wrapped, or list each new textwrap use in "
        f"_OTHER_LINE_WRAPPERS with what it wraps: {new_wrappers}"
    )
    assert not gone_wrappers, f"drop these from _OTHER_LINE_WRAPPERS: {gone_wrappers}"


def test_the_scan_reads_each_part_and_whether_its_call_keeps() -> None:
    source = (
        "import textwrap as tw\n"
        "from textwrap import fill, dedent\n"
        "def note(path, name, flag):\n"
        "    render._print_wrapped(f'{path} is unreadable')\n"
        "    render._print_wrapped('remove ' + name + ' now', keep=(name,))\n"
        "    _print_wrapped(path if flag else 'fixed text', (path,))\n"
        "    _print_wrapped('fixed text only')\n"
        "    print(tw.wrap(path, 40), tw.dedent(name))\n"
    )
    tree = ast.parse(source)
    assert sorted(_wrapped_values(tree)) == [
        ("note", "name", True),
        ("note", "path", False),
        ("note", "path", True),
    ]
    assert sorted(_textwrap_line_breaks(tree)) == [
        ("<module>", "from textwrap import fill"),
        ("note", "textwrap.wrap"),
    ]
    values, _wrappers = _scan()
    assert values[
        ("doctor_checks/access.py", "_doctor_name_grant_platform_scope", "refusal.detail")
    ] == frozenset({True})
