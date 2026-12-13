"""Guard Crew's native Knowledge extraction routing without changing its index."""
from __future__ import annotations

import ast
from pathlib import Path
from .crew_patch_common import PatchError

OWNER = 'src/kiro_crew/knowledge/llm_pool.py'
PREFIX = 'src/kiro_crew/'
_MARK = '# Kiro BYO: knowledge extraction must not silently spend Kiro credits.'
_PICK = '''    # Kiro BYO: knowledge extraction must not silently spend Kiro credits.
    _byo_data = _read_config() if config is None else config
    if _section(_byo_data, "agent").get("acp_backend") == "kiro-byo":
        _byo_backend = resolve_selected_backend(backend_from_stored("kiro-byo"))
        if (_byo_backend != "kiro-byo" or not capabilities_for(_byo_backend).honors_zero_tool_ban
                or not _session_path_serves(_byo_backend, sessions)):
            raise KnowledgeHarnessUnavailable("Kiro BYO Knowledge runtime unavailable; Kiro fallback blocked")
        return _byo_backend
'''
# RC6 gives the extraction pool its own explicit backend pick. Only use the
# BYO guard for that pick (or inherited BYO when no pick was configured).
_PICK_WITH_KEY = _PICK.replace(
    '    if _section(_byo_data, "agent").get("acp_backend") == "kiro-byo":\n',
    '    _byo_pick = _extraction_pick.stored_pick(_byo_data, pick_key)\n'
    '    if _byo_pick is None:\n'
    '        _byo_pick = _section(_byo_data, "agent").get("acp_backend")\n'
    '    if _byo_pick == "kiro-byo":\n',
)
_FALLBACK = '''    # Kiro BYO: knowledge extraction must not silently spend Kiro credits.
    if _section(_read_config(), "agent").get("acp_backend") == "kiro-byo":
        raise KnowledgeHarnessUnavailable("Kiro BYO Knowledge refused Kiro fallback: " + str(reason))
'''

_FALLBACK_V2 = _FALLBACK.replace(
    '    if _section(_read_config(), "agent").get("acp_backend") == "kiro-byo":\n',
    '    if byo_backend == "kiro-byo" or (byo_backend is None and _section(_read_config(), "agent").get("acp_backend") == "kiro-byo"):\n',
)
# Only the two native selection fallback calls and the worker's actual backend
# fallback may be rewritten. Preserve native permission, zero-tool and LTS gates.
_FALLBACK_PARAM = ", *, byo_backend=None"


def _function(tree, name):
    matches = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    if len(matches) != 1:
        raise PatchError(f'Knowledge pool owner {name} missing or ambiguous')
    return matches[0]


def _fallback_calls(tree, pick):
    def calls(node):
        return [n for n in ast.walk(node) if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name) and n.func.id == '_kiro_fallback']
    selection = calls(pick)
    workers = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'AcpWorker']
    worker = calls(workers[0]) if len(workers) == 1 else []
    # Full host has exactly three sites. A reduced unit fixture has two.
    if len(selection) != 2 or (workers and (len(workers) != 1 or len(worker) != 1)) or len(calls(tree)) != len(selection) + len(worker):
        raise PatchError('Knowledge fallback call inventory changed')
    return [(n, 'resolved') for n in selection] + [(n, 'acp_backend') for n in worker]


def _one(text, old, new):
    if text.count(old) != 1:
        raise PatchError('Knowledge fallback source anchor ambiguous')
    return text.replace(old, new, 1)


def _strip_owned(text):
    # Exact previous current-host patch may upgrade in place. Never reconstruct
    # unknown upstream or partially edited BYO source.
    if _MARK not in text:
        return text
    if text.count(_MARK) != 2 or text.count(_PICK_WITH_KEY) != 1:
        raise PatchError('partial Knowledge BYO patch')
    if _FALLBACK_V2 in text:
        if text.count(_FALLBACK_V2) != 1:
            raise PatchError('partial Knowledge fallback patch')
        tree = ast.parse(text)
        pick = _function(tree, '_get_acp_backend')
        for node, expected in _fallback_calls(tree, pick):
            if len(node.args) != 1 or len(node.keywords) != 1 or node.keywords[0].arg != 'byo_backend' or ast.unparse(node.keywords[0].value) != expected:
                raise PatchError('Knowledge fallback ownership changed')
            fragment = ast.get_source_segment(text, node)
            # Multiline worker call uses the existing final trailing newline.
            if fragment is None:
                raise PatchError('Knowledge fallback call missing')
            suffix = ', byo_backend=' + expected
            text = _one(text, fragment, _one(fragment, suffix, ''))
        fallback = _function(ast.parse(text), '_kiro_fallback')
        line = text.splitlines(keepends=True)[fallback.lineno-1]
        text = _one(text, line, _one(line, _FALLBACK_PARAM, ''))
        text = _one(text, _FALLBACK_V2, '')
    else:
        text = _one(text, _FALLBACK, '')
    return _one(text, _PICK_WITH_KEY, '')


def patch_owner(text: str) -> str:
    original = _strip_owned(text)
    tree = ast.parse(original)
    pick = _function(tree, '_get_acp_backend')
    fallback = _function(tree, '_kiro_fallback')
    _function(tree, '_session_path_serves')
    if not any(isinstance(n, ast.ClassDef) and n.name == 'KnowledgeHarnessUnavailable' for n in tree.body):
        raise PatchError('Knowledge pool refusal contract unavailable')
    args = {a.arg for a in pick.args.args + pick.args.kwonlyargs}
    if not {'config', 'sessions', 'pick_key'} <= args or [a.arg for a in fallback.args.args] != ['reason'] or fallback.args.kwonlyargs:
        raise PatchError('Knowledge pool routing signature changed')
    if not all(any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(pick))
               for name in ('_read_config', '_section', 'backend_from_stored', 'resolve_selected_backend',
                            'capabilities_for', '_session_path_serves', '_kiro_fallback')):
        raise PatchError('Knowledge pool selection or zero-tool contract changed')
    if not any(isinstance(n, ast.Return) and isinstance(n.value, ast.Name) and n.value.id == 'ACP_BACKEND_KIRO'
               for n in ast.walk(fallback)):
        raise PatchError('Knowledge fallback contract changed')
    if not any(isinstance(n, ast.Call) and ast.unparse(n.func) == '_extraction_pick.stored_pick'
               and [ast.unparse(a) for a in n.args] == ['data', 'pick_key'] for n in ast.walk(pick)):
        raise PatchError('Knowledge explicit extraction backend contract changed')
    rendered = original
    for node, expected in _fallback_calls(tree, pick):
        if len(node.args) != 1 or node.keywords:
            raise PatchError('Knowledge native fallback call changed')
        fragment = ast.get_source_segment(original, node)
        if not fragment or not fragment.endswith(')'):
            raise PatchError('Knowledge fallback call layout changed')
        # Insert after the one argument, before any trailing comma/newline.
        arg = ast.get_source_segment(original, node.args[0])
        if not arg:
            raise PatchError('Knowledge fallback argument missing')
        rendered = _one(rendered, fragment, _one(fragment, arg, arg + ', byo_backend=' + expected))
    line = original.splitlines(keepends=True)[fallback.lineno-1]
    # Current host and reduced fixture both use a single-line definition.
    if '):' in line:
        new_line = line.replace('):', _FALLBACK_PARAM + '):', 1)
    elif ') ->' in line:
        new_line = line.replace(') ->', _FALLBACK_PARAM + ') ->', 1)
    else:
        raise PatchError('Knowledge fallback definition layout changed')
    rendered = _one(rendered, line, new_line)
    lines = rendered.splitlines(keepends=True)
    tree = ast.parse(rendered)
    edits = []
    for name, block in (('_get_acp_backend', _PICK_WITH_KEY), ('_kiro_fallback', _FALLBACK_V2)):
        fn = _function(tree, name)
        i = 1 if ast.get_docstring(fn) is not None else 0
        if len(fn.body) <= i or fn.body[i].col_offset != 4:
            raise PatchError('Knowledge pool body layout changed')
        edits.append((fn.body[i].lineno - 1, block))
    for index, block in sorted(edits, reverse=True):
        lines[index:index] = [block]
    rendered = ''.join(lines)
    compile(rendered, OWNER, 'exec')
    return rendered


SESSION_OWNER = PREFIX + 'knowledge/llm_pool_session.py'
_SESSION_MARK = '# Kiro BYO: verify the actual BYO session, not the KAS registration.'
_CONFIRM = '''        # Kiro BYO: verify the actual BYO session, not the KAS registration.
        if self._backend == "kiro-byo":
            from kiro_byo.host.crew_knowledge_patch import confirmed_byo_background_session
            if not confirmed_byo_background_session(session):
                raise _pool.KnowledgeSpecUnconfirmed(
                    "knowledge_spec_unconfirmed: BYO background session has no verified zero-tool acknowledgement; document text not sent")
        else:
            await _confirm_session(session)
'''
_MODEL = '''        if self._backend == "kiro-byo":
            from kiro_byo.host.crew_knowledge_patch import resolve_knowledge_model
            try:
                model = await asyncio.to_thread(resolve_knowledge_model, model)
            except Exception as exc:
                raise _pool.KnowledgeHarnessUnavailable("BYO Knowledge concrete model unavailable; no Kiro fallback") from exc
'''
_LANGUAGE_MARK = '# Kiro BYO: guard generated knowledge metadata language.'
_LANGUAGE_WRAPPER = '''    async def send_message(self, prompt: str, timeout: float = _pool.DEFAULT_TIMEOUT) -> str:
        # Kiro BYO: guard generated knowledge metadata language.
        if self._backend != "kiro-byo":
            return await self._byo_send_message_once(prompt, timeout=timeout)
        from kiro_byo.knowledge_language_guard import guarded_extraction
        return await guarded_extraction(self._byo_send_message_once, prompt, timeout)

'''
_STRICT = '''                strict_model=self._backend == "kiro-byo",
                retry_rejected_model=self._backend != "kiro-byo",
'''


def confirmed_byo_background_session(session) -> bool:
    # Only the host adapter's verified ACP acknowledgement can set this marker.
    sid = getattr(session, 'session_id', None)
    return (isinstance(sid, str) and bool(sid)
            and getattr(session, 'byo_zero_tool_session_id', None) == sid)


def resolve_knowledge_model(requested: str | None) -> str:
    from ..config import load_catalog_config
    from ..acp.acp_server import AcpServer
    config = load_catalog_config()
    resolved = AcpServer._knowledge_model_selection(config, requested or '')
    if resolved is None:
        raise ValueError('No usable BYO Knowledge model')
    return config.public_model_id(resolved[1])


def _patch_session_owner_previous(text: str) -> str:
    """Guard shared-session confirmation in the inline and shielded worker layouts."""
    tree = ast.parse(text)
    owners = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'SessionWorker']
    if len(owners) != 1:
        raise PatchError('Knowledge shared SessionWorker missing or ambiguous')
    owner = owners[0]
    methods = {n.name: n for n in owner.body if isinstance(n, ast.AsyncFunctionDef)}
    if not {'_confirm_session', '_check', 'send_message'} <= methods.keys():
        raise PatchError('Knowledge shared SessionWorker lifecycle changed')
    if _SESSION_MARK in text:
        if text.count("        model = await asyncio.to_thread(extraction_backend.worker_model, self._backend_key)\n") != 1:
            raise PatchError("Knowledge RC6 shared session model resolver changed")
        if not all(text.count(block) == 1 for block in (_CONFIRM, _MODEL)) or text.count(_STRICT) + text.count(_STRICT.replace("                ", "            ")) != 1:
            raise PatchError('partial Knowledge BYO session patch')
        if _LANGUAGE_MARK in text:
            if text.count(_LANGUAGE_WRAPPER) != 1 or '_byo_send_message_once' not in methods:
                raise PatchError('partial Knowledge metadata language patch')
            return text
        return _patch_language_worker(text)
    lines = text.splitlines(keepends=True)
    def in_method(method, fragment):
        node = methods[method]
        return ''.join(lines[node.lineno-1:node.end_lineno]).count(fragment) == 1
    confirmation = '        await _confirm_session(session)\n'
    model = '        model = await asyncio.to_thread(extraction_backend.worker_model, self._backend_key)\n'
    # 0.16 shields a separate _call task. Keep the model/receipt guards on
    # the actual call, without undoing native cancellation and shutdown logic.
    callback_method = '_call' if '_call' in methods else 'send_message'
    callback_owner = methods[callback_method]
    calls = [n for n in ast.walk(callback_owner) if isinstance(n, ast.Call)
             and ast.unparse(n.func) == 'run_bg_oneliner']
    if len(calls) != 1:
        raise PatchError('Knowledge shared session dispatch changed')
    call = calls[0]
    keywords = {k.arg: k for k in call.keywords}
    if ('confirm_session' not in keywords or 'model' not in keywords
            or ast.unparse(keywords['confirm_session'].value) != 'functools.partial(self._confirm_session, model=model)'
            or ast.unparse(keywords['model'].value) != 'model'
            or {'strict_model', 'retry_rejected_model'} & keywords.keys()):
        raise PatchError('Knowledge shared session dispatch contract changed')
    if callback_method == '_call':
        forwards = [n for n in ast.walk(methods['send_message']) if isinstance(n, ast.Call)
                    and ast.unparse(n.func) == 'self._call']
        if (len(forwards) != 1 or [ast.unparse(a) for a in forwards[0].args] != ['prompt']
                or {k.arg: ast.unparse(k.value) for k in forwards[0].keywords} != {'model': 'model', 'timeout': 'timeout'}):
            raise PatchError('Knowledge shared session shielded model forwarding changed')
    callback = lines[keywords['confirm_session'].lineno - 1]
    indent = callback[:len(callback) - len(callback.lstrip())]
    if callback != indent + 'confirm_session=functools.partial(self._confirm_session, model=model),\n':
        raise PatchError('Knowledge shared session callback layout changed')
    strict = ''.join(indent + line.lstrip() for line in _STRICT.splitlines(keepends=True))
    if not all((in_method('_confirm_session', confirmation), in_method('send_message', model),
                in_method(callback_method, callback),
                in_method('_check', 'if not await _lite_spec_toolless(self._sessions, self._backend):'))):
        raise PatchError('Knowledge shared session confirmation/model seam changed')
    if any(text.count(fragment) != 1 for fragment in (confirmation, model, callback)):
        raise PatchError('Knowledge shared session seam ambiguous')
    rendered = text.replace(confirmation, _CONFIRM).replace(model, model + _MODEL).replace(callback, callback + strict)
    return _patch_language_worker(rendered)


def _patch_language_worker(text: str) -> str:
    tree = ast.parse(text)
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'SessionWorker')
    matches = [n for n in owner.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'send_message']
    if len(matches) != 1 or any(getattr(n, 'name', '') == '_byo_send_message_once' for n in owner.body):
        raise PatchError('Knowledge language worker seam ambiguous')
    method = matches[0]
    if [a.arg for a in method.args.args] != ['self', 'prompt', 'timeout'] or method.decorator_list:
        raise PatchError('Knowledge language worker signature changed')
    lines = text.splitlines(keepends=True)
    index = method.lineno - 1
    if not lines[index].startswith('    async def send_message('):
        raise PatchError('Knowledge language worker layout changed')
    lines[index] = lines[index].replace('async def send_message(', 'async def _byo_send_message_once(', 1)
    lines[index:index] = [_LANGUAGE_WRAPPER]
    rendered = ''.join(lines)
    compile(rendered, SESSION_OWNER, 'exec')
    return rendered


def read_explicit_knowledge_model() -> str:
    from kiro_crew.config.loader import KiroCrewConfig
    return resolve_knowledge_model(KiroCrewConfig.load().knowledge.extraction_model)


def patch_session_owner(text: str) -> str:
    # Exact migration of the previous BYO-only model resolution block.
    # Crew's non-BYO model resolver remains unchanged.
    old = "model = await asyncio.to_thread(resolve_knowledge_model, model)"
    new = "model = await asyncio.to_thread(read_explicit_knowledge_model)"
    old_import = "from kiro_byo.host.crew_knowledge_patch import resolve_knowledge_model"
    new_import = "from kiro_byo.host.crew_knowledge_patch import read_explicit_knowledge_model"
    if new in text:
        if text.count(new) != 1 or text.count(new_import) != 1:
            raise PatchError("partial explicit Knowledge role migration")
        original = text.replace(new, old, 1).replace(new_import, old_import, 1)
        if patch_session_owner(original) != text:
            raise PatchError("Knowledge explicit role fixed point changed")
        return text
    text = _patch_session_owner_previous(text)
    if text.count(old) != 1 or text.count(old_import) != 1:
        raise PatchError("Knowledge explicit role seam changed")
    text = text.replace(old, new, 1).replace(old_import, new_import, 1)
    compile(text, SESSION_OWNER, "exec")
    return text
