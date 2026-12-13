#!/usr/bin/env python3
"""Offline, read-only compatibility evidence for an upstream Crew source ZIP.

Supports both full GitHub source archives and the user's path-preserving subset.
No imports from upstream, no edits to a host, no version promotion. A partial
archive never counts as full host integration evidence.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import inspect
import json
from pathlib import Path
import sys
import zipfile

CORE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE / 'src'))
from kiro_byo.host import backend_patch as crew12_patch

PREFIX = 'src/kiro_crew/'
OVERLAY = CORE / 'integration/kiro_crew/current/overlay/src/kiro_crew/acp/harness/kiro_byo.py'


def source(z: zipfile.ZipFile, relative: str) -> str | None:
    path = relative.removeprefix(PREFIX)
    candidates = [name for name in z.namelist() if name == path or name == "kiro_crew/" + path or name == PREFIX + path
                  or name.endswith('/' + PREFIX + path)]
    if len(candidates) > 1:
        raise ValueError(f'ambiguous upstream file: {relative}')
    # Use the same universal-newline normalization as installed-source preflight.
    # Preserve archive bytes and the archive SHA separately.
    return z.read(candidates[0]).decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n') if candidates else None


def method(text: str, class_name: str, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    tree = ast.parse(text)
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name]
    if len(classes) != 1:
        raise ValueError(f'missing or ambiguous class {class_name}')
    matches = [node for node in classes[0].body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    if len(matches) != 1:
        raise ValueError(f'missing or ambiguous {class_name}.{name}')
    return matches[0]


def signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> inspect.Signature:
    args = node.args
    p = inspect.Parameter
    positional = args.posonlyargs + args.args
    first_default = len(positional) - len(args.defaults)
    result = [p(arg.arg, p.POSITIONAL_ONLY if i < len(args.posonlyargs) else p.POSITIONAL_OR_KEYWORD,
                default=None if i >= first_default else p.empty) for i, arg in enumerate(positional)]
    if args.vararg:
        result.append(p(args.vararg.arg, p.VAR_POSITIONAL))
    result.extend(p(arg.arg, p.KEYWORD_ONLY, default=None if default is not None else p.empty)
                  for arg, default in zip(args.kwonlyargs, args.kw_defaults))
    if args.kwarg:
        result.append(p(args.kwarg.arg, p.VAR_KEYWORD))
    return inspect.Signature(result)


def check_named_base_parameters(base: inspect.Signature, adapter: inspect.Signature) -> list[str]:
    """All explicit host parameters must be explicitly accepted, not just **kwargs."""
    errors = []
    for name, param in base.parameters.items():
        if param.kind in {param.VAR_POSITIONAL, param.VAR_KEYWORD}:
            errors.append(f'variadic upstream parameter needs review: {name}')
            continue
        actual = adapter.parameters.get(name)
        if actual is None:
            errors.append(f'missing explicit parameter {name}')
        elif actual.kind != param.kind:
            errors.append(f'parameter kind changed: {name}')
        elif param.default is not param.empty and actual.default is actual.empty:
            errors.append(f'optional upstream parameter made required: {name}')
    positional_kinds = {inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD}
    expected = [p.name for p in base.parameters.values() if p.kind in positional_kinds]
    actual = [p.name for p in adapter.parameters.values() if p.kind in positional_kinds]
    if actual[:len(expected)] != expected:
        errors.append('positional parameter order changed')
    # Check a minimally populated call as well; the adapter may not introduce
    # a new required parameter absent from the base contract.
    positional = [None for p in base.parameters.values() if p.kind in {p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD} and p.default is p.empty]
    keywords = {p.name: None for p in base.parameters.values() if p.kind == p.KEYWORD_ONLY and p.default is p.empty}
    try:
        adapter.bind(*positional, **keywords)
    except TypeError as exc:
        errors.append(str(exc))
    return errors


def projection_state(call: ast.Call) -> dict[str, str]:
    """Signature acceptance is not support for a restricted tool projection."""
    keywords = {k.arg: k.value for k in call.keywords}
    result = {}
    for name, default in (('zero_tools', False), ('builtin_tools', None)):
        value = keywords.get(name)
        if value is None and None not in keywords:
            result[name] = 'default'
        elif isinstance(value, ast.Constant) and value.value is default:
            result[name] = 'default'
        elif (name == 'zero_tools' and isinstance(value, ast.Constant) and value.value is True
              or name == 'builtin_tools' and isinstance(value, ast.Tuple) and not value.elts):
            result[name] = 'supported_shape_requires_e2e'
        elif isinstance(value, (ast.Constant, ast.Tuple, ast.List, ast.Dict, ast.Set)):
            result[name] = 'nondefault_refused'
        else:
            result[name] = 'dynamic_review_required'
    return result


def mirror_concerns(base: str) -> dict:
    """Compare official concern enum with the actual generated BYO mirror.

    A compilable registry is insufficient when upstream adds a required ruling.
    This is static coverage evidence only, not proof of runtime enforcement.
    """
    from kiro_byo.host.crew_shared_patch import _KIRO_BYO_MIRROR_SHARED
    classes = [n for n in ast.parse(base).body if isinstance(n, ast.ClassDef) and n.name == 'Concern']
    if len(classes) != 1:
        raise ValueError('missing or ambiguous Crew mirror Concern enum')
    names = {target.id for n in classes[0].body if isinstance(n, ast.Assign)
             for target in n.targets if isinstance(target, ast.Name) and target.id.isupper()}
    if not names:
        raise ValueError('Crew mirror Concern enum has no recognized members')
    rulings = method(_KIRO_BYO_MIRROR_SHARED, 'KiroByoMirror', 'rulings')
    dictionaries = [n.value for n in ast.walk(rulings) if isinstance(n, ast.Return) and isinstance(n.value, ast.Dict)]
    if len(dictionaries) != 1:
        raise ValueError('missing or ambiguous BYO mirror ruling table')
    keys = {n.attr for n in dictionaries[0].keys if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name) and n.value.id == 'Concern'}
    deferred = {}
    # A guarded optional enum member applies only on hosts that expose it.
    # Match the exact generated conditional shape, not arbitrary nested dicts.
    for key, value in zip(dictionaries[0].keys, dictionaries[0].values):
        if key is not None or not isinstance(value, ast.IfExp):
            continue
        condition = ast.parse('hasattr(Concern, "TOOLS_SETTINGS")', mode='eval').body
        if (ast.dump(value.test) == ast.dump(condition)
                and isinstance(value.body, ast.Dict) and len(value.body.keys) == 1
                and ast.dump(value.body.keys[0]) == ast.dump(ast.parse('Concern.TOOLS_SETTINGS', mode='eval').body)
                and isinstance(value.orelse, ast.Dict) and not value.orelse.keys
                and 'TOOLS_SETTINGS' in names):
            keys.add('TOOLS_SETTINGS')
            ruling = value.body.values[0]
            if (isinstance(ruling, ast.Call) and ruling.args
                    and ast.dump(ruling.args[0]) == ast.dump(ast.parse('D.NO_CHANNEL', mode='eval').body)):
                deferred['TOOLS_SETTINGS'] = 'no_channel; unsupported nonempty settings refused'
    missing = sorted(names - keys)
    extra = sorted(keys - names)
    return {'state': 'needs_review' if missing or extra or deferred else 'static_coverage_only',
            'upstream_concerns': sorted(names), 'missing_rulings': missing,
            'extra_rulings': extra, 'deferred_rulings': deferred}


def audit(path: Path) -> dict:
    overlay = OVERLAY.read_text(encoding='utf-8')
    output = {'archive_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
              'seams': {}, 'harness_signatures': {}, 'session_meta_calls': {},
              'windows_e2e': 'not_verified', 'release_approved': False}
    missing = False
    review = False
    with zipfile.ZipFile(path) as z:
        for rel in crew12_patch.TARGET_FILES:
            try:
                text = source(z, rel)
                if text is None:
                    output['seams'][rel] = 'not_supplied'
                    missing = True
                    continue
                result = crew12_patch.inspect(rel, text)
                if result.state == 'clean':
                    patched = crew12_patch.patch_text(rel, text)
                    compile(patched, rel, 'exec')
                    if crew12_patch.patch_text(rel, patched) != patched:
                        raise ValueError('transform is not idempotent')
                    output['seams'][rel] = 'clean_transform_compiles_and_is_idempotent'
                elif result.state == 'patched' and rel.endswith('/config/loader_builders.py'):
                    from kiro_byo.host.crew_current_patch import native_member_loader_read_only
                    if native_member_loader_read_only(text):
                        output['seams'][rel] = 'native_read_only_contract_verified'
                    else:
                        output['seams'][rel] = {'state': result.state, 'detail': result.detail}
                        review = True
                else:
                    output['seams'][rel] = {'state': result.state, 'detail': result.detail}
                    review = True
            except (ValueError, SyntaxError, RuntimeError, UnicodeError) as exc:
                output['seams'][rel] = {'state': 'needs_review', 'detail': str(exc)}
                review = True
        try:
            mirror_base = source(z, 'providers/mirrors/base.py')
            if mirror_base is None:
                output['mirror_concerns'] = {'state': 'not_supplied'}
                missing = True
            else:
                output['mirror_concerns'] = mirror_concerns(mirror_base)
                review = review or output['mirror_concerns']['state'] == 'needs_review'
        except (ValueError, SyntaxError, UnicodeError) as exc:
            output['mirror_concerns'] = {'state': 'needs_review', 'detail': str(exc)}
            review = True
        try:
            base = source(z, 'acp/harness/base.py')
            base_error = ''
        except (ValueError, UnicodeError) as exc:
            base, base_error = None, str(exc)
            review = True
        for name, owner in [('session_meta','HarnessAdapter'), ('session_extras','HarnessAdapter'),
                            ('after_session_start','HarnessAdapter'), ('apply_spawn_env','LaunchAdapter')]:
            if base is None:
                output['harness_signatures'][name] = {'state': 'needs_review', 'detail': base_error} if base_error else 'not_supplied'
                missing = True
                continue
            base_owners = [owner, 'HarnessAdapter'] if name == 'apply_spawn_env' else [owner]
            checks = []
            for owner in base_owners:
                try:
                    actual = method(overlay, 'KiroByoHarness', name)
                    upstream = method(base, owner, name)
                    errors = check_named_base_parameters(signature(upstream), signature(actual))
                    if isinstance(upstream, ast.AsyncFunctionDef) != isinstance(actual, ast.AsyncFunctionDef):
                        errors.append('async/sync mismatch')
                except (ValueError, SyntaxError, TypeError) as exc:
                    errors = [str(exc)]
                review = review or bool(errors)
                checks.append({'owner': owner, 'errors': errors})
            output['harness_signatures'][name] = checks
        for rel in ('acp/runtime_session_create.py', 'acp/runtime_session_load.py'):
            try:
                text = source(z, rel)
                if text is None:
                    output['session_meta_calls'][rel] = 'not_supplied'
                    missing = True
                    continue
                sig = signature(method(overlay, 'KiroByoHarness', 'session_meta'))
                calls = []
                for call in ast.walk(ast.parse(text)):
                    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                            and call.func.attr == 'session_meta'):
                        errors = []
                        if any(isinstance(arg, ast.Starred) for arg in call.args) or any(k.arg is None for k in call.keywords):
                            errors.append('dynamic arguments require review')
                        else:
                            try:
                                sig.bind(None, *[None for _ in call.args], **{k.arg: None for k in call.keywords})
                            except TypeError as exc:
                                errors.append(str(exc))
                        projection = projection_state(call)
                        review = review or bool(errors) or any(v != 'default' for v in projection.values())
                        calls.append({'line': call.lineno, 'keywords': [k.arg for k in call.keywords],
                                      'errors': errors, 'projection': projection})
                output['session_meta_calls'][rel] = calls or {'state': 'no_call_found'}
                review = review or not calls
            except (ValueError, SyntaxError, TypeError, UnicodeError) as exc:
                output['session_meta_calls'][rel] = {'state': 'needs_review', 'detail': str(exc)}
                review = True
    output['scope'] = 'source_subset_only' if missing else 'all_listed_sources_supplied_not_e2e'
    output['contract_status'] = 'needs_review' if review else 'incomplete' if missing else 'static_checks_passed_not_e2e'
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source_zip', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--strict', action='store_true', help='Exit nonzero for incomplete or review-required evidence')
    args = parser.parse_args()
    report = audit(args.source_zip)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(f"Crew source audit: {report['scope']}; {report['contract_status']}; release_approved=false")
    if args.strict and report['contract_status'] != 'static_checks_passed_not_e2e':
        raise SystemExit(2)
