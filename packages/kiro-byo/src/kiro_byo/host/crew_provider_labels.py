"""Guard the split provider-label owner without changing host permissions.

Select the additional existing-file seam from the installed source, not a version.
Both files participate in the same installer manifest and import-closure checks.
"""
from __future__ import annotations

import ast
import io
import tokenize
from pathlib import Path

from . import crew_patch_common as c

PatchError = c.PatchError

PREFIX = 'src/kiro_crew/'
TYPES = PREFIX + 'acp/types.py'
OWNER = PREFIX + 'acp/provider_labels.py'
CANON = 'kiro_crew.agent_sdk.backends'
LABELS = 'kiro_crew.acp.provider_labels'
LEGACY = 'kiro_crew.acp_backends'
IDENT = 'ACP_BACKEND_KIRO_BYO'
LABEL = 'PROVIDER_LABEL_KIRO_BYO'
DEFAULT = 'PROVIDER_LABEL_DEFAULT'
MAP = 'PROVIDER_LABEL_BY_BACKEND'


def _bindings(tree: ast.Module, name: str) -> list[ast.AST]:
    return [n for n in tree.body if (
        isinstance(n, ast.ImportFrom) and any((a.asname or a.name) == name for a in n.names)
        or isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and any(
            isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store) and x.id == name
            for x in ast.walk(n))
        or isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name)]


def _imported(node: ast.AST, module: str, name: str) -> bool:
    return (isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == module
            and sum(a.name == name and a.asname is None for a in node.names) == 1)


def _assignment(tree: ast.Module, name: str) -> ast.Assign | ast.AnnAssign:
    nodes = _bindings(tree, name)
    if len(nodes) != 1 or not isinstance(nodes[0], (ast.Assign, ast.AnnAssign)) or c._assignment_name(nodes[0]) != name:
        raise c.PatchError(f'provider labels: ambiguous or missing assignment {name}')
    return nodes[0]


def _name(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _literal(node: ast.AST | None, value: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == value


def split_layout(text: str) -> bool:
    """A direct re-export of BOTH original bindings, or their legacy definitions."""
    tree = c._parse(text)
    nodes = [_bindings(tree, n) for n in (DEFAULT, MAP)]
    if all(len(b) == 1 and _imported(b[0], LABELS, n) for b, n in zip(nodes, (DEFAULT, MAP))):
        return True
    if all(len(b) == 1 and isinstance(b[0], (ast.Assign, ast.AnnAssign))
           and c._assignment_name(b[0]) == n for b, n in zip(nodes, (DEFAULT, MAP))):
        return False
    raise c.PatchError('provider labels: unknown or ambiguous definition/re-export in acp/types.py')


def _owner_state(text: str) -> bool:
    tree = c._parse(text)
    default = _assignment(tree, DEFAULT)
    mapping = _assignment(tree, MAP).value
    if not _literal(default.value, 'acp') or not isinstance(mapping, ast.Dict):
        raise c.PatchError('provider labels: default or mapping contract changed')
    if not all(isinstance(k, ast.Name) and isinstance(v, ast.Name) for k, v in zip(mapping.keys, mapping.values)):
        raise c.PatchError('provider labels: unknown mapping expression')
    keys = [k.id for k in mapping.keys]
    if len(keys) != len(set(keys)) or not any(_name(k, 'ACP_BACKEND_KIRO') and _name(v, DEFAULT)
                                               for k, v in zip(mapping.keys, mapping.values)):
        raise c.PatchError('provider labels: duplicate key or native default mapping changed')
    native = _bindings(tree, 'ACP_BACKEND_KIRO')
    if len(native) != 1 or not any(_imported(native[0], m, 'ACP_BACKEND_KIRO') for m in (LEGACY, CANON)):
        raise c.PatchError('provider labels: native backend identity import changed')
    identity, label = _bindings(tree, IDENT), _bindings(tree, LABEL)
    if not identity and not label and IDENT not in keys:
        if 'kiro_byo' in text.lower() or 'kirobyo' in text.lower():
            raise c.PatchError('provider labels: unknown partial BYO owner')
        return False
    if (len(identity) != 1 or not _imported(identity[0], CANON, IDENT)
            or len(label) != 1 or not _literal(_assignment(tree, LABEL).value, 'kiro_byo')
            or not any(_name(k, IDENT) and _name(v, LABEL) for k, v in zip(mapping.keys, mapping.values))):
        raise c.PatchError('provider labels: partial or modified BYO owner')
    return True


def _facade_state(text: str) -> bool:
    if not split_layout(text):
        raise c.PatchError('provider labels: expected split facade')
    tree = c._parse(text)
    identity, label = _bindings(tree, IDENT), _bindings(tree, LABEL)
    if not identity and not label:
        if 'kiro_byo' in text.lower() or 'kirobyo' in text.lower():
            raise c.PatchError('provider labels: unknown partial BYO facade')
        return False
    if (len(identity) != 1 or not _imported(identity[0], CANON, IDENT)
            or len(label) != 1 or not _imported(label[0], LABELS, LABEL)):
        raise c.PatchError('provider labels: partial or modified BYO facade')
    return True


def patch_owner(text: str) -> str:
    if _owner_state(text):
        return text
    tree = c._parse(text)
    native = _bindings(tree, 'ACP_BACKEND_KIRO')[0]
    text = c._insert_after_line(text, native.end_lineno, f'from {CANON} import {IDENT}')
    text = c._insert_after_assignment(text, DEFAULT, f'{LABEL} = "kiro_byo"', f'{LABEL} = "kiro_byo"')
    text = c._add_dict_entry(text, MAP, f'{IDENT}:', f'{IDENT}: {LABEL},')
    if not _owner_state(text):
        raise c.PatchError('provider labels: owner transform did not close')
    return text


def patch_facade(text: str) -> str:
    if _facade_state(text):
        return text
    anchor = max(n.end_lineno for name in (DEFAULT, MAP) for n in _bindings(c._parse(text), name))
    # New explicit imports preserve all upstream import formatting and bindings.
    text = c._insert_after_line(text, anchor, f'from {CANON} import {IDENT}\nfrom {LABELS} import {LABEL}')
    if not _facade_state(text):
        raise c.PatchError('provider labels: facade transform did not close')
    return text




def closure_issues(sources: dict[str, str]) -> list[str]:
    if TYPES not in sources:
        return []
    try:
        split = split_layout(sources[TYPES])
        if split:
            if OWNER not in sources or not _owner_state(sources[OWNER]) or not _facade_state(sources[TYPES]):
                raise c.PatchError('split owner and facade must both be patched in the same transaction')
        elif OWNER in sources:
            raise c.PatchError('unexpected split owner in legacy transaction')
    except c.PatchError as exc:
        return [f'{TYPES}: {exc}']
    return []


def _facade_upstream_signature(text: str) -> tuple[str, tuple[str, ...]]:
    """Remove only the two validated BYO aliases, preserving Crew's full AST.

    Older installs or an import formatter can group those aliases with existing
    imports instead of using our two separate lines. Neither unrelated import
    order nor any upstream statement, comment, or type directive is ignored.
    """
    tree = ast.parse(text, type_comments=True)
    compile(tree, TYPES, 'exec')
    if not _facade_state(text):
        raise c.PatchError('provider labels: expected a fully patched facade')
    owned = {(CANON, IDENT), (LABELS, LABEL)}
    body = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            remaining = [a for a in node.names
                         if not (a.asname is None and (node.module, a.name) in owned)]
            if not remaining:
                continue
            node.names = remaining
        body.append(node)
    tree.body = body
    comments = tuple(token.string for token in tokenize.generate_tokens(io.StringIO(text).readline)
                     if token.type == tokenize.COMMENT)
    return ast.dump(tree, include_attributes=False), comments


def _equivalent_facade_replay(current: str, rendered: str) -> bool:
    """Permit a different rendering of the same owned facade, not a new baseline.

    Both versions must already prove the exact BYO bindings. Comparing the
    complete remaining syntax and comments keeps foreign changes fail-closed.
    This exception is intentionally NOT used for the definition owner, where
    label values and the mapping itself are security-sensitive.
    """
    try:
        return _facade_upstream_signature(current) == _facade_upstream_signature(rendered)
    except (c.PatchError, SyntaxError, ValueError, tokenize.TokenError):
        return False


def validate_backup(relative: str, current: str, backup: str, state: str) -> None:
    """Never accept a stale same-version label backup as a pristine restore."""
    split = relative == OWNER or split_layout(current)
    if relative == TYPES and split_layout(backup) != split:
        raise c.PatchError(f'provider label backup layout differs: {relative}')
    if state == 'clean' and backup != current:
        raise c.PatchError(f'provider label pristine backup differs from current official source: {relative}')
    if split and state == 'patched':
        render = patch_owner if relative == OWNER else patch_facade
        rendered = render(backup)
        if rendered == backup:
            raise c.PatchError(f'provider label backup is not pristine: {relative}')
        if rendered == current:
            return
        if relative == TYPES and _equivalent_facade_replay(current, rendered):
            return
        raise c.PatchError(
            f'provider label backup does not reproduce installed source: {relative}; '
            'upstream source or backup differs beyond proven BYO import/formatting changes; '
            'preserve both files and repair the Crew source before retrying'
        )
