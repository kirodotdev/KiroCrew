"""Current Crew RC6+ source-contract transforms. Crew retains member selection,
permissions and orchestration; BYO validates native ownership before installation.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import crew_slot_patch as slot_patch
from . import crew_shared_patch as shared
from . import crew_patch_common as c

PatchError = c.PatchError
_P = 'src/kiro_crew/'
_CORE = _P+'agent_sdk/backends.py'
_OWNER_LOAD = _P+'acp/runtime_session_load.py'
_HANDLERS = _P+'dashboard/chat_handlers.py'
_LOADER_BUILDERS = _P+'config/loader_builders.py'
_STEERING_CAP = 'ACP_BACKENDS_CREW_LOADS_SPEC_STEERING'

_CAPABILITIES = {
    'backends_mcp.py': (
        'ACP_BACKENDS_SESSION_MCP_ARRAY',
        'ACP_BACKENDS_MARKDOWN_AGENT_SPECS',
        'ACP_BACKENDS_USER_LEVEL_AGENT_SPECS_ONLY',
        'ACP_BACKENDS_HONOR_ZERO_TOOL_BAN',
        # Crew owns OAuth and proxies remote MCP calls without sharing grants.
        # BYO emits trusted MCP identity + exact args in session/request_permission.
        'ACP_BACKENDS_CREW_OAUTH_BRIDGE',
    ),
    'backends_members.py': ('ACP_BACKENDS_MEMBER_CAPABILITIES','ACP_BACKENDS_MEMBER_DISPATCH','ACP_BACKENDS_MEMBER_PANEL','ACP_BACKENDS_MATE_WORKER_KIT'),
    'backends_sessions.py': (
        'ACP_BACKENDS_SESSION_SHARING','ACP_BACKENDS_ACP_RUNTIME',
        'ACP_BACKENDS_SESSION_EVICTION','ACP_BACKENDS_HARNESS_OWNED_SESSIONS',
    ),
    'backends_turns.py': ('ACP_BACKENDS_STEER','ACP_BACKENDS_COMPACT','ACP_BACKENDS_INLINE_COMPACTION'),
    'backends_models.py': (
        'ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION','ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION',
        'ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION','ACP_BACKENDS_ADVERTISED_MODEL_SELECTION',
    ),
    'backends_routing.py': ('ACP_BACKENDS_SIDE_READONLY','ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS'),
}

TARGET_FILES = (
    _CORE,
    *(_P+'agent_sdk/'+name for name in _CAPABILITIES),
    _P+'agent_sdk/backends_launch.py',
    _P+'acp/types.py',
    _P+'agent_sdk/host_auth.py',
    _P+'acp/harness/__init__.py', _OWNER_LOAD,
    _P+'providers/mirrors/registry.py',_LOADER_BUILDERS,
    _P+'dashboard/handlers/agents.py',
    _P+'dashboard/chat_api/slot_effort.py',
)


def _core(text: str) -> str:
    text = c._insert_after_assignment(text, 'ACP_BACKEND_KIRO',
        '# Kiro BYO registered ACP backend (source-guarded 0.12 owner)\n'
        'ACP_BACKEND_KIRO_BYO = "kiro-byo"',
        'ACP_BACKEND_KIRO_BYO = "kiro-byo"')
    for name in ('ACP_BACKENDS_KNOWN','ACP_BACKENDS_INDEPENDENT_SETUP'):
        text = c._add_collection_expr(text,name,'ACP_BACKEND_KIRO_BYO')
    text = c._add_dict_entry(text,'POLICY_ID_BY_BACKEND',
        'ACP_BACKEND_KIRO_BYO:', 'ACP_BACKEND_KIRO_BYO: ACP_BACKEND_KIRO_BYO,')
    marker='register_selectable_backend(ACP_BACKEND_KIRO_BYO)'
    if marker not in text:
        text=text.rstrip('\n')+'\n\n# Kiro BYO registers after Crew imports its routing owner.\n'+marker+'\n'
    return text


def _owner(text: str, name: str) -> str:
    text=c._add_import_name(text,'kiro_crew.agent_sdk.backends','ACP_BACKEND_KIRO_BYO')
    for cap in _CAPABILITIES[name]:
        text=c._add_collection_expr(text,cap,'ACP_BACKEND_KIRO_BYO')
    if name == 'backends_turns.py':
        text = c._add_collection_expr(text, 'ACP_BACKENDS_STEER_RETRACT', 'ACP_BACKEND_KIRO_BYO')
    if name=='backends_models.py':
        text=c._add_dict_entry(text,'EFFORT_CONFIG_OPTION_IDS','ACP_BACKEND_KIRO_BYO:',
            'ACP_BACKEND_KIRO_BYO: "effortLevel",')
        text=c._add_dict_entry(text,'_MODEL_REGISTRY_NAMESPACE_BY_BACKEND',
            'ACP_BACKEND_KIRO_BYO:', 'ACP_BACKEND_KIRO_BYO: "kiro_byo",')
    if name=='backends_routing.py':
        # RC6 owns scoped steering; missing capability is incompatible.
        text=c._add_collection_expr(text,_STEERING_CAP,'ACP_BACKEND_KIRO_BYO')
        text=c._insert_before_class_member(text,'Routing','UNVERIFIED',
            '    # Every BYO native and MCP tool execution invokes Crew permission.\n'
            '    ACP_PERMISSION_GATE = "acp_permission_gate"',
            'ACP_PERMISSION_GATE = "acp_permission_gate"')
        text=c._add_dict_entry(text,'ACP_BACKEND_ROUTING','ACP_BACKEND_KIRO_BYO:',
            'ACP_BACKEND_KIRO_BYO: Routing.ACP_PERMISSION_GATE,')
    return text


def _launch(text: str) -> str:
    text=c._add_import_name(text,'kiro_crew.agent_sdk.backends','ACP_BACKEND_KIRO_BYO')
    return c._add_dict_entry(text,'ACP_BACKEND_LAUNCH','ACP_BACKEND_KIRO_BYO:',c._KIRO_BYO_LAUNCH)


def _load(text: str) -> str:
    """Adapt the guarded session/load seam across single/multiline imports.

    RC2 changed only the *presentation* of the acp.types import here. Select
    the import through its parsed binding, then verify the KAS-only projection
    branch and insert the BYO condition. No fuzzy substring or version gate may
    widen an unrelated KAS branch or introduce an unchecked tool route.
    """
    import ast

    tree = c._parse(text)
    imports = [node for node in tree.body if isinstance(node, ast.ImportFrom)
               and node.module == 'kiro_crew.acp.types'
               and any(alias.name == 'ACP_BACKEND_KAS' and alias.asname is None
                       for alias in node.names)]
    if len(imports) != 1 or imports[0].end_lineno is None:
        raise PatchError('ACP types backend import changed or ambiguous')
    functions = [node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                 and node.name == 'load_session' and node.end_lineno is not None]
    if len(functions) != 1:
        raise PatchError('session/load owner moved or duplicated')
    fn = functions[0]
    guards = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.If):
            continue
        raw = ast.parse('if self._acp_backend == ACP_BACKEND_KAS: pass').body[0].test
        patched = ast.parse('if self._acp_backend in {ACP_BACKEND_KAS, ACP_BACKEND_KIRO_BYO}: pass').body[0].test
        if (ast.dump(node.test, include_attributes=False) not in
                {ast.dump(raw, include_attributes=False), ast.dump(patched, include_attributes=False)}):
            continue
        # The projection belongs to the session/load owner, never some other
        # KAS usage. The first statement must call the existing host-owned
        # custom-agent generator; a new host shape needs a new audit.
        if not node.body or not isinstance(node.body[0], ast.Assign):
            raise PatchError('session/load agent projection guard changed')
        call = node.body[0].value
        if (not isinstance(call, ast.Await) or not isinstance(call.value, ast.Call)
                or not isinstance(call.value.func, ast.Attribute)
                or call.value.func.attr != '_kas_custom_agents'):
            raise PatchError('session/load agent projection owner changed')
        guards.append((node, ast.dump(node.test, include_attributes=False) ==
                       ast.dump(patched, include_attributes=False)))
    if len(guards) != 1:
        raise PatchError('session/load KAS projection guard missing or ambiguous')
    guard, already_patched = guards[0]
    byo_import = [node for node in tree.body if isinstance(node, ast.ImportFrom)
                  and node.module == 'kiro_crew.agent_sdk.backends'
                  and any(alias.name == 'ACP_BACKEND_KIRO_BYO' and alias.asname is None
                          for alias in node.names)]
    if len(byo_import) > 1 or (already_patched and len(byo_import) != 1):
        raise PatchError('session/load BYO backend import inconsistent')

    lines = text.splitlines(keepends=True)
    if guard.lineno is None or guard.end_lineno is None:
        raise PatchError('session/load guard location missing')
    if not already_patched:
        # Prior AST validation proves the unique KAS-only guard and its
        # _kas_custom_agents projection. Patch only the expression span.
        # Equivalent multiline/parenthesized formatting stays accepted.
        test = guard.test
        if not all(isinstance(v, int) for v in (
                test.lineno, test.end_lineno, test.col_offset, test.end_col_offset)):
            raise PatchError('session/load guard test location missing')
        begin, finish = test.lineno - 1, test.end_lineno - 1
        if begin < 0 or finish >= len(lines):
            raise PatchError('session/load test location out of bounds')
        before = lines[begin].encode('utf-8')[:test.col_offset]
        after = lines[finish].encode('utf-8')[test.end_col_offset:]
        expression = b'self._acp_backend in {ACP_BACKEND_KAS, ACP_BACKEND_KIRO_BYO}'
        lines[begin:finish + 1] = [(before + expression + after).decode('utf-8')]
    if not byo_import:
        # An independent module-level import, after the existing types import;
        # leaves Crew's multiline import and all original call sites intact.
        insertion = imports[0].end_lineno
        lines.insert(insertion, 'from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO\n')
    result = ''.join(lines)
    c._parse(result)
    return result


# Historical symbol name retained for internal tests, not a host-version fallback.
def _loader_rc1_inherit_equivalent(text: str) -> str:
    import ast

    tree = c._parse(text)
    owners = [n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == '_read_backend_choice']
    if len(owners) != 1:
        raise PatchError('Crew member backend loader owner moved')
    owner = owners[0]
    if ([arg.arg for arg in owner.args.args] != ['section', 'agent_data', 'key']
            or [arg.arg for arg in owner.args.kwonlyargs] != ['inherit']
            or len(owner.args.kw_defaults) != 1
            or not isinstance(owner.args.kw_defaults[0], ast.Constant)
            or owner.args.kw_defaults[0].value is not None):
        raise PatchError('Crew member inheritance signature moved')

    # Compare the complete Crew-owned inheritance arm, including its explicit
    # `is None` / member-key gate and its fallback reporting.  No substring or
    # version-name heuristics authorize a rewrite.
    expected = c._parse("""def _template():
    if value is None and key == _MEMBER_HARNESS_KEY and inherit is not None:
        from kiro_crew.agent_sdk.backends import crewmate_inherited_backend
        inherited, fell_back = crewmate_inherited_backend(inherit)
        if fell_back:
            _note_member_fallback(inherit, inherited)
        value = inherited if inherited in selectable_backends() else None
    elif value is None:
        default = section.default(key)
        value = default if default in selectable_backends() else None
    elif key == _MEMBER_HARNESS_KEY and value == ACP_BACKEND_KIRO:
        value = ACP_BACKEND_KAS
        _note_member_remap(agent_data.get(key), value)
    elif value == ACP_BACKEND_KIRO and not _resolved_kas_bundle(agent_data):
        value = kiro_cli_pick_backend()
""").body[0].body[0]
    def same(a, b):
        return ast.dump(a, include_attributes=False) == ast.dump(b, include_attributes=False)

    body = owner.body
    base = c._parse('value = backend_from_stored(agent_data.get(key))').body[0]
    # RC6 validates malformed config before reading the backend choice.
    malformed = c._parse("""if agent_data.get(key) == MALFORMED_BACKEND_FLOOR:
    from kiro_crew.acp_backends import governance_floor_backend
    return governance_floor_backend()
""").body[0]
    guard_positions = [i for i, node in enumerate(body) if same(node, malformed)]
    floor_imports = [node for node in body if isinstance(node, ast.ImportFrom)
                     and node.level == 0 and node.module == 'kiro_crew.config.validation'
                     and len(node.names) == 1
                     and node.names[0].name == 'MALFORMED_BACKEND_FLOOR'
                     and node.names[0].asname is None]
    if len(guard_positions) != 1 or len(floor_imports) != 1:
        raise PatchError('Crew native malformed backend floor guard changed')
    matches = []
    for i in range(len(body)):
        if not same(body[i], base):
            continue
        # No gap is permitted other than a verified malformed-floor guard.
        if (i > 0 and guard_positions == [i-1] and i + 1 < len(body)
                and same(body[i+1], expected)):
            matches.append((i, i+1, 'upstream-before-value'))
    if len(matches) != 1:
        raise PatchError('Crew native member inheritance owner/decision changed')
    _value_idx, arm_idx, _shape = matches[0]
    normalizer = c._parse('return _normalize_acp_backend(value)').body[0]
    if not any(isinstance(n, ast.Return) and same(n, normalizer)
               for n in body[arm_idx+1:]):
        raise PatchError('Crew native backend normalization gate changed')

    arm = body[arm_idx]
    if arm.col_offset != 4 or arm.lineno is None:
        raise PatchError('Crew native member inheritance indentation moved')
    # Crew 0.13+ already owns the eligibility decision. Never insert a
    # preemptive BYO selection before crewmate_inherited_backend(inherit):
    # that bypasses capability checks and may produce BYO -> BYO fallback.
    return text


def native_member_loader_read_only(text: str) -> bool:
    """Recognize the official native inheritance arm with no BYO references.

    This is a source contract, not a release/version whitelist. Old synthetic
    inheritance overrides are not a current host contract.
    """
    import ast
    try:
        _loader_rc1_inherit_equivalent(text)
        tree = c._parse(text)
    except (PatchError, SyntaxError, ValueError):
        return False
    return not any(
        (isinstance(node, ast.Name) and node.id == 'ACP_BACKEND_KIRO_BYO')
        or (isinstance(node, ast.alias) and node.name == 'ACP_BACKEND_KIRO_BYO')
        for node in ast.walk(tree)
    )


def _loader_builders(text: str) -> str:
    """RC6+ owns member selection. Validate it, never synthesize a BYO default."""
    if not native_member_loader_read_only(text):
        raise PatchError('Crew current native member inheritance changed or contains an old BYO override; restore pristine current host source')
    return text


def _handlers(text: str) -> str:
    # 0.11 moved compose to _facade_compose but keeps slot_effort as an owner.
    import ast
    tree=c._parse(text)
    calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and
           isinstance(n.func,ast.Name) and n.func.id=='_facade_compose']
    if len(calls)!=1 or not any(isinstance(n,ast.Name) and n.id=='_owner_slot_effort'
                                 for n in ast.walk(calls[0])):
        raise PatchError('0.11 dashboard owner composition seam moved')
    if slot_patch._BACKEND_IMPORT not in text:
        span,node=c._import_span(text,'kiro_crew.agent_sdk.backends')
        text=c._insert_after_line(text,node.end_lineno or span.end,slot_patch._BACKEND_IMPORT)
    for helper in slot_patch._HELPERS:
        text=c._add_import_name(text,slot_patch._SLOT_EFFORT_MODULE,helper)
    return text


def patch_text(relative: str, text: str) -> str:
    rel=relative.replace('\\','/')
    if rel==_CORE: patched=_core(text)
    elif rel.startswith(_P+'agent_sdk/') and rel.removeprefix(_P+'agent_sdk/') in _CAPABILITIES:
        patched=_owner(text,rel.removeprefix(_P+'agent_sdk/'))
    elif rel==_P+'agent_sdk/backends_launch.py': patched=_launch(text)
    elif rel==_OWNER_LOAD: patched=_load(text)
    elif rel==_LOADER_BUILDERS: patched=_loader_builders(text)
    elif rel==_HANDLERS: patched=_handlers(text)
    elif rel==_P+'dashboard/chat_api/slot_effort.py': patched=slot_patch._patch_slot_effort(text)
    elif rel in shared._PATCHERS: patched=shared.patch_text(rel,text)
    else: raise PatchError(f'no Crew 0.11 transform for {rel}')
    c._parse(patched)
    return patched



def _previous_member_capability_installation(text: str, rendered: str) -> bool:
    """Upgrade only a recognized earlier BYO-owned member capability seam.

    Older releases registered dispatch, panel and sometimes Worker Kit, but
    lacked the 0.13 saved-spec capability.  Because the app can be updated
    after its previous patch was installed, reject foreign/partial edits yet
    permit the *exact* additional capability entries, transactionally.
    """
    import ast

    tree = c._parse(text)
    imports = [node for node in tree.body if isinstance(node, ast.ImportFrom)
               and node.module == 'kiro_crew.agent_sdk.backends'
               and any(alias.name == 'ACP_BACKEND_KIRO_BYO' and alias.asname is None
                       for alias in node.names)]
    if len(imports) != 1:
        return False

    names = _CAPABILITIES['backends_members.py']
    declarations: dict[str, bool] = {}
    for node in tree.body:
        name = c._assignment_name(node)
        if name not in names:
            continue
        if name in declarations:
            return False
        value = getattr(node, 'value', None)
        if value is None:
            return False
        uses = sum(isinstance(part, ast.Name) and part.id == 'ACP_BACKEND_KIRO_BYO'
                   for part in ast.walk(value))
        if uses > 1:
            return False
        declarations[name] = uses == 1

    if (set(declarations) != set(names)
            or declarations['ACP_BACKENDS_MEMBER_CAPABILITIES']
            or not declarations['ACP_BACKENDS_MEMBER_DISPATCH']
            or not declarations['ACP_BACKENDS_MEMBER_PANEL']):
        return False
    # Both historical variants exist: before or after Mate Worker Kit landed.
    try:
        expected = text
        for name in names:
            if not declarations[name]:
                expected = c._add_collection_expr(expected, name, 'ACP_BACKEND_KIRO_BYO')
        return (rendered != text and rendered == expected
                and patch_text('src/kiro_crew/agent_sdk/backends_members.py', rendered) == rendered)
    except (PatchError, ValueError, SyntaxError):
        return False


def _previous_owned_oauth_bridge_capability(text: str, rendered: str) -> bool:
    """Accept exactly the new BYO OAuth bridge membership in an old owned seam.

    The prior release already registered the other four MCP capabilities. This
    migration changes only the new collection's one identifier and refuses a
    foreign insertion or a modified Crew collection.
    """
    import ast

    rel = _P + 'agent_sdk/backends_mcp.py'
    try:
        tree = c._parse(text)
        imports = [node for node in tree.body if isinstance(node, ast.ImportFrom)
                   and node.module == 'kiro_crew.agent_sdk.backends'
                   and sum(a.name == 'ACP_BACKEND_KIRO_BYO' and a.asname is None
                           for a in node.names) == 1]
        if len(imports) != 1:
            return False
        expected_caps = set(_CAPABILITIES['backends_mcp.py'])
        seen = set()
        for node in tree.body:
            name = c._assignment_name(node)
            if name not in expected_caps:
                continue
            if name in seen:
                return False
            seen.add(name)
            expr = getattr(node, 'value', None)
            uses = sum(isinstance(part, ast.Name) and part.id == 'ACP_BACKEND_KIRO_BYO'
                       for part in ast.walk(expr))
            if uses != (0 if name == 'ACP_BACKENDS_CREW_OAUTH_BRIDGE' else 1):
                return False
        if seen != expected_caps:
            return False
        expected = c._add_collection_expr(text, 'ACP_BACKENDS_CREW_OAUTH_BRIDGE',
                                          'ACP_BACKEND_KIRO_BYO')
        return (rendered != text and expected == rendered and patch_text(rel, rendered) == rendered)
    except (PatchError, ValueError, SyntaxError):
        return False


# Reconstruct the exact BYO-owned 0.2.5 catalogue helper before this fix.
# Old installed Crew sources use that helper; recognizing its exact AST lets
# the installer upgrade it transactionally without weakening foreign-edit checks.
_PREVIOUS_AGENTS_MODEL_HELPER = c._KIRO_BYO_MODEL_HELPER_BOTFIX1.replace(
    "    if _catalog_error:\n        namespace = model_registry_namespace(ACP_BACKEND_KIRO_BYO)\n",
    "    if not model_rows or not type_rows:\n        namespace = model_registry_namespace(ACP_BACKEND_KIRO_BYO)\n",
    1,
).replace(
    "    # configured_default belongs to the Crew host config, not necessarily\n"
    "    # to the active BYO Provider catalogue.  Never launder a stale KAS/CLI\n"
    "    # model pin back into the selectable BYO model list.\n",
    "    default = (configured_default or \"\").strip()\n"
    "    if default and _normalize_model_key(default) != \"auto\" and not default.startswith(\"kiro-byo-type:\"):\n"
    "        return [\n"
    "            {\n"
    "                \"model_name\": default,\n"
    "                \"display_name\": default,\n"
    "                \"description\": \"Configured default\",\n"
    "                \"context_window\": model_registry.model_window(default) or 0,\n"
    "            }\n"
    "        ]\n",
    1,
).replace(
    "    # ACP advertisement is a recovery path ONLY if reading BYO's catalogue\n"
    "    # failed.  A successfully read empty provider list is authoritative; old\n"
    "    # session advertisements must not resurrect models after a provider removal.\n",
    "",
    1,
)

# The immediately preceding RC3 dashboard shipped Core/Auto as a Mode.
# Reconstruct its exact helpers for an owned, in-place upgrade. These variants
# are allowed ONLY by the full Crew-AST equality check below.
_PREVIOUS_RC3_CORE_CATALOG_HELPER = c._KIRO_BYO_MODEL_HELPER_BOTFIX1.replace(
    'if model_rows and mode_pack and mode_pack != "core":',
    'if model_rows and mode_pack:', 1,
).replace(
    '                # Retired Core/Auto sentinels are not user-facing Modes.\n'
    '                if name.startswith("kiro-byo-type:core:"):\n'
    '                    continue\n', '', 1,
)
_PREVIOUS_RC3_CORE_RESOLVED_HELPER = c._KIRO_BYO_RESOLVED_MODEL_HELPER_092.replace(
    'if not mode_pack or mode_pack == "core" or not mode_type or not getattr(api_cfg, "models", None):',
    'if not mode_pack or not mode_type or not getattr(api_cfg, "models", None):', 1,
)

# The earlier 0.2.5 builds used this *owned* member-backend display helper.
# It was replaced when fail-closed member execution routing was added.  Older
# installs may therefore be valid but no longer byte-identical to this build.
# Recognize the exact historical function, not arbitrary BYO-looking source.
_PREVIOUS_AGENTS_MEMBER_BACKEND_HELPER = '''def _kiro_byo_effective_member_backend(cfg: Any) -> str:
    """Respect Crew's independently configured member-DM backend.

    A global chat selection does not transfer authority to change another
    session class's backend. BYO for member DMs must be selected explicitly.
    """
    return getattr(cfg.agent, "member_acp_backend", "")
'''

_R81_AGENTS_MEMBER_BACKEND_HELPER = '''def _kiro_byo_effective_member_backend(cfg: Any) -> str:
    """Return effective new-member backend; do not rewrite stored preferences.

    Kiro BYO mode routes new member sessions through BYO and refuses a
    conflicting per-session official override.  Crew's saved member preference
    remains untouched and becomes effective again when exiting BYO mode.
    """
    if getattr(cfg.agent, "acp_backend", "") == ACP_BACKEND_KIRO_BYO:
        return ACP_BACKEND_KIRO_BYO
    return getattr(cfg.agent, "member_acp_backend", "")
'''


def _previous_owned_rc3_core_model_upgrade(text: str, rendered: str) -> bool:
    """One exact RC3 Core-mode UI/catalog upgrade, preserving Crew-owned code.

    Unlike older Crew variants, RC3 uses native member-inheritance routing,
    so it has no BYO-owned member helper. Only these two BYO functions may
    differ, and their *entire* prior implementations must match the known
    pre-fix snippets before accepting an existing installation.
    """
    import ast
    try:
        before, after = c._parse(text), c._parse(rendered)
        owned = {
            '_kiro_byo_models': ((_PREVIOUS_RC3_CORE_CATALOG_HELPER, c._KIRO_BYO_MODEL_HELPER_BOTFIX1, c._KIRO_BYO_MODEL_HELPER_PRE_CONTEXT_SYNC, c._KIRO_BYO_MODEL_HELPER_LEGACY_AUTO, c._KIRO_BYO_MODEL_HELPER_PRE_AI_SELECTION, c._KIRO_BYO_MODEL_HELPER), c._KIRO_BYO_MODEL_HELPER),
            '_kiro_byo_resolved_model': (
                (_PREVIOUS_RC3_CORE_RESOLVED_HELPER, c._KIRO_BYO_RESOLVED_MODEL_HELPER_092, c._KIRO_BYO_RESOLVED_MODEL_HELPER_BOTFIX1, c._KIRO_BYO_RESOLVED_MODEL_HELPER), c._KIRO_BYO_RESOLVED_MODEL_HELPER,
            ),
        }
        def body_map(tree):
            result = {}
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in owned:
                    if node.name in result:
                        return {}
                    result[node.name] = ast.dump(node, include_attributes=False)
            return result
        old_funcs, new_funcs = body_map(before), body_map(after)
        if set(old_funcs) != set(owned) or set(new_funcs) != set(owned):
            return False
        for name, (old_helper, new_helper) in owned.items():
            if (old_funcs[name] not in {ast.dump(c._parse(prior).body[0], include_attributes=False) for prior in old_helper}
                    or new_funcs[name] != ast.dump(c._parse(new_helper).body[0], include_attributes=False)):
                return False
        def without_owned(tree):
            return ast.dump(ast.Module(body=[
                node for node in tree.body
                if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in owned)
            ], type_ignores=[]), include_attributes=False)
        if without_owned(before) != without_owned(after):
            return False
        # Ensure this is an integrated model owner, not an unrelated module
        # whose helper names happen to collide.
        return ('ACP_BACKEND_KIRO_BYO' in text
                and 'async def api_models(' in text
                and '_kiro_byo_models(request' in text
                and patch_text(_P + 'dashboard/handlers/agents.py', rendered) == rendered)
    except (ValueError, SyntaxError, PatchError, TypeError):
        return False


def _previous_owned_agents_installation(text: str, rendered: str) -> bool:
    """Accept only a provably BYO-owned agents.py helper upgrade.

    Refuse partial patch fragments and unrecognized edits.  Prior builds
    already installed the catalogue helper, BYO model-discovery branch and
    member-pin call site.  The current version only needs to replace BYO-owned
    helpers or complete their BYO-owned resolved-model wrapper.  AST comparison
    of all other nodes proves the transform does not mutate Crew-owned logic.
    """
    import ast

    rel = _P + 'dashboard/handlers/agents.py'
    helpers = {
        '_kiro_byo_models': (_PREVIOUS_AGENTS_MODEL_HELPER, _PREVIOUS_RC3_CORE_CATALOG_HELPER, c._KIRO_BYO_MODEL_HELPER_BOTFIX1, c._KIRO_BYO_MODEL_HELPER_PRE_CONTEXT_SYNC, c._KIRO_BYO_MODEL_HELPER_LEGACY_AUTO, c._KIRO_BYO_MODEL_HELPER_PRE_AI_SELECTION, c._KIRO_BYO_MODEL_HELPER,),
        '_kiro_byo_effective_member_backend': (
            _PREVIOUS_AGENTS_MEMBER_BACKEND_HELPER,
            _R81_AGENTS_MEMBER_BACKEND_HELPER,
            c._KIRO_BYO_EFFECTIVE_MEMBER_BACKEND_HELPER,
        ),
        '_kiro_byo_resolved_model': (_PREVIOUS_RC3_CORE_RESOLVED_HELPER, c._KIRO_BYO_RESOLVED_MODEL_HELPER_092, c._KIRO_BYO_RESOLVED_MODEL_HELPER_BOTFIX1, c._KIRO_BYO_RESOLVED_MODEL_HELPER,),
    }
    try:
        before, after = c._parse(text), c._parse(rendered)

        def signature(node: ast.AST) -> str:
            return ast.dump(node, include_attributes=False)

        def functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
            result = {}
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in helpers:
                    if node.name in result:
                        raise ValueError('duplicate BYO helper')
                    result[node.name] = node
            return result

        found = functions(before)
        rendered_helpers = functions(after)
        if not {'_kiro_byo_models', '_kiro_byo_effective_member_backend'} <= found.keys():
            return False
        if set(rendered_helpers) != set(helpers):
            return False
        # The model-catalogue code must be the exact bundled BYO-owned code.
        # Earlier candidate builds have the same helper, while the member
        # backend helper has the two known implementations listed above.
        for name, node in found.items():
            if not any(
                signature(node) == signature(c._parse(snippet).body[0])
                for snippet in helpers[name]
            ):
                return False
        for name, node in rendered_helpers.items():
            if signature(node) != signature(c._parse(helpers[name][-1]).body[0]):
                return False

        # Ownership also requires three cooperating Crew integration anchors,
        # not just a coincidental comment/string/helper name.
        imported = any(
            isinstance(node, ast.ImportFrom)
            and node.module in {'kiro_crew.acp_backends', 'kiro_crew.agent_sdk.backends'}
            and any(alias.name == 'ACP_BACKEND_KIRO_BYO' for alias in node.names)
            for node in before.body
        )
        pin = next((node for node in before.body
                    if isinstance(node, ast.FunctionDef)
                    and node.name == '_pin_entitlement_backend'), None)
        models_endpoint = next((node for node in before.body
                                if isinstance(node, ast.AsyncFunctionDef)
                                and node.name == 'api_models'), None)
        if not imported or pin is None or models_endpoint is None:
            return False
        if not any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == '_kiro_byo_effective_member_backend'
            for node in ast.walk(pin)
        ):
            return False
        if not any(
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and any(isinstance(operand, ast.Name) and operand.id == 'ACP_BACKEND_KIRO_BYO'
                    for operand in ast.walk(node.test))
            and any(isinstance(expr, ast.Call)
                    and isinstance(expr.func, ast.Name)
                    and expr.func.id == '_kiro_byo_models'
                    for expr in ast.walk(node))
            for node in ast.walk(models_endpoint)
        ):
            return False

        # Remove *only* BYO-owned top-level helper definitions and the
        # BYO-owned resolved-model binding from both ASTs, then compare the
        # remaining full Crew semantic trees for exact equality.
        def without_owned(tree: ast.Module) -> str:
            result = []
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in helpers:
                    continue
                if (isinstance(node, ast.Assign)
                        and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)
                        and node.targets[0].id == 'api_kirocrew_agent_resolved_model'
                        and isinstance(node.value, ast.Name)
                        and node.value.id == '_kiro_byo_resolved_model'):
                    continue
                if (isinstance(node, ast.ImportFrom)
                        and node.module in {'kiro_crew.acp_backends', 'kiro_crew.agent_sdk.backends'}):
                    # R73 retires the backend facade. Ignore only the known BYO
                    # import moving from that facade to the real owner; compare
                    # every other imported symbol and Crew-owned AST unchanged.
                    names = [a for a in node.names if a.name != 'ACP_BACKEND_KIRO_BYO']
                    if names:
                        result.append(ast.ImportFrom(module=node.module, names=names, level=node.level))
                    continue
                result.append(node)
            return signature(ast.Module(body=result, type_ignores=[]))

        if without_owned(before) != without_owned(after):
            return False
        # Complete the old integration in no more than one deterministic step.
        return rendered != text and patch_text(rel, rendered) == rendered
    except (ValueError, SyntaxError, PatchError, StopIteration, TypeError):
        return False


def _previous_owned_types_facade_import(text: str, rendered: str) -> bool:
    """Verify the only difference is BYO moving off the retired ACP facade.

    R72's installed types.py is otherwise a fully patched owned seam.  Compare
    the complete semantic tree after removing just the BYO identity import;
    no changed Crew statements, symbols or authority may pass as an upgrade.
    """
    import ast

    rel = _P + 'acp/types.py'
    try:
        before, after = c._parse(text), c._parse(rendered)
        def has_import(tree: ast.Module, module: str) -> bool:
            return any(isinstance(node, ast.ImportFrom)
                       and node.module == module
                       and sum(a.name == 'ACP_BACKEND_KIRO_BYO' and a.asname is None
                               for a in node.names) == 1 for node in tree.body)
        if not (has_import(before, 'kiro_crew.acp_backends')
                and has_import(after, 'kiro_crew.agent_sdk.backends')):
            return False
        if has_import(after, 'kiro_crew.acp_backends'):
            return False
        if not any(isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name)
                           and target.id == 'PROVIDER_LABEL_KIRO_BYO'
                           for target in node.targets) for node in before.body):
            return False
        def strip_owned_import(tree: ast.Module) -> str:
            result = []
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.module in {
                        'kiro_crew.acp_backends', 'kiro_crew.agent_sdk.backends'}:
                    names = [a for a in node.names if a.name != 'ACP_BACKEND_KIRO_BYO']
                    if len(names) != len(node.names):
                        if names:
                            result.append(ast.ImportFrom(module=node.module, names=names,
                                                         level=node.level))
                        continue
                result.append(node)
            return ast.dump(ast.Module(body=result, type_ignores=[]),
                            include_attributes=False)
        return (strip_owned_import(before) == strip_owned_import(after)
                and patch_text(rel, rendered) == rendered)
    except (ValueError, SyntaxError, PatchError, TypeError):
        return False


def _previous_owned_registry_facade_import(text: str, rendered: str) -> bool:
    """Accept only the old BYO registry's exact identity-import relocation.

    This is the upgrade path for affected installations that could not boot
    Crew. No Crew-owned class, capability, mirror or policy expression may
    change as part of the migration.
    """
    import ast

    try:
        before, after = c._parse(text), c._parse(rendered)
        old_import = [n for n in before.body if isinstance(n, ast.ImportFrom)
                      and n.module == 'kiro_crew.acp_backends'
                      and any(a.name == 'ACP_BACKEND_KIRO_BYO' for a in n.names)]
        new_import = [n for n in after.body if isinstance(n, ast.ImportFrom)
                      and n.module == 'kiro_crew.agent_sdk.backends'
                      and len(n.names) == 1
                      and n.names[0].name == 'ACP_BACKEND_KIRO_BYO'
                      and n.names[0].asname is None]
        if len(old_import) != 1 or len(new_import) != 1:
            return False
        if any(isinstance(n, ast.ImportFrom)
               and n.module == 'kiro_crew.agent_sdk.backends'
               and any(a.name == 'ACP_BACKEND_KIRO_BYO' for a in n.names)
               for n in before.body):
            return False
        if not all(marker in text for marker in shared._REQUIRED_MARKERS[
                _P + 'providers/mirrors/registry.py']):
            return False

        def without_identity_import(module: ast.Module) -> str:
            statements = []
            for n in module.body:
                if (isinstance(n, ast.ImportFrom)
                        and n.module in {'kiro_crew.acp_backends',
                                         'kiro_crew.agent_sdk.backends'}):
                    aliases = [a for a in n.names if a.name != 'ACP_BACKEND_KIRO_BYO']
                    if len(aliases) != len(n.names):
                        if aliases:
                            statements.append(ast.ImportFrom(
                                module=n.module, names=aliases, level=n.level))
                        continue
                statements.append(n)
            return ast.dump(ast.Module(body=statements, type_ignores=[]),
                            include_attributes=False)

        return (rendered != text
                and without_identity_import(before) == without_identity_import(after)
                and patch_text(_P + 'providers/mirrors/registry.py', rendered) == rendered)
    except (ValueError, SyntaxError, PatchError, TypeError):
        return False


@dataclass(frozen=True)
class TransformInspection:
    state:str
    detail:str=''


def inspect(relative:str,text:str)->TransformInspection:
    try:
        changed=patch_text(relative,text)
    except PatchError as exc:
        # A retired seam has no transform registered any more (e.g.
        # member_sessions.py: BYO退役后不再给它打补丁). "no transform" on a
        # file that carries NO BYO trace means it is a clean, unpatched
        # official source -- which is exactly the state a retired seam should
        # be in. Report it as clean so the retirement check passes instead of
        # mistaking "no rule" for "foreign/partial". A file that still carries
        # BYO trace falls through to the real incompatible verdict below.
        if (str(exc).startswith('no Crew') and ' transform for ' in str(exc)
                and 'kiro_byo' not in text.lower() and 'kirobyo' not in text.lower()
                and '# Kiro BYO:' not in text):
            return TransformInspection('clean','retired seam is clean official source (no BYO transform, no BYO trace)')
        return TransformInspection('incompatible',str(exc))
    if changed==text:
        return TransformInspection('patched','idempotent owned source')
    if relative.replace('\\', '/') == _P + 'acp/harness/__init__.py' and (
        "\nfrom kiro_crew.acp.harness.kiro_byo import KiroByoHarness\n" in text
        and "\n    ACP_BACKEND_KIRO_BYO: KiroByoHarness,\n" in text
    ):
        return TransformInspection('upgradeable', 'replace the previous eager BYO harness registration')
    if ('kiro_byo' in text.lower() or 'kirobyo' in text.lower()
            or '# Kiro BYO: Crew owns member backend selection' in text):
        rel = relative.replace('\\', '/')
        if rel == _P + 'agent_sdk/backends_turns.py':
            try:
                expected = c._add_collection_expr(text, 'ACP_BACKENDS_STEER_RETRACT', 'ACP_BACKEND_KIRO_BYO')
            except PatchError:
                expected = text
            if changed == expected != text:
                return TransformInspection('upgradeable', 'existing BYO turn owner gains native steer retract')
        if rel == _P + 'agent_sdk/backends_routing.py':
            # Upgrade an existing BYO install only when the added steering
            # membership is the entire diff to the current fixed point.
            try:
                expected = c._add_collection_expr(text, _STEERING_CAP, 'ACP_BACKEND_KIRO_BYO')
            except PatchError:
                expected = text
            if changed == expected != text:
                return TransformInspection('upgradeable', 'existing BYO routing gains Crew steering delivery')
        if (rel == _P + 'agent_sdk/backends_mcp.py'
                and _previous_owned_oauth_bridge_capability(text, changed)):
            return TransformInspection(
                'upgradeable',
                'verified BYO-owned MCP capability upgraded with Crew OAuth bridge',
            )
        if (rel == _P + 'providers/mirrors/registry.py'
                and shared._upgrade_owned_mirror_rulings(text) == changed
                and patch_text(rel, changed) == changed):
            return TransformInspection('upgradeable', 'verified BYO-owned mirror ruling upgrade; Crew source unchanged')
        if (rel == _P + 'providers/mirrors/registry.py'
                and _previous_owned_registry_facade_import(text, changed)):
            return TransformInspection(
                'upgradeable',
                'verified old BYO mirror registry import; Crew AST unchanged',
            )
        if (rel == _P + 'acp/types.py'
                and _previous_owned_types_facade_import(text, changed)):
            return TransformInspection(
                'upgradeable',
                'verified R72 BYO facade identity import; full Crew AST unchanged',
            )
        if (rel == _P + 'dashboard/chat_api/slot_effort.py'
                and text.replace('                    _byo_default = _kiro_byo_type_selection_id(_cfg.mode_pack, _cfg.mode_type)',
                    '                    from kiro_byo.protocol import default_type_selection_id\n                    _byo_default = default_type_selection_id(_cfg)', 1) == changed
                and patch_text(rel, changed) == changed):
            return TransformInspection('upgradeable', 'verified BYO-owned automatic decision selection upgrade')
        if (rel == _P + 'dashboard/chat_api/slot_effort.py'
                and text.replace('if _old_type and (not _target_pack or (_target_pack == _raw_pack and not _backend_changed)):', 'if _old_type and _target_pack and _target_pack == _raw_pack and not _backend_changed and not _raw_lower.endswith(":auto"):', 1) == changed
                and patch_text(rel, changed) == changed):
            return TransformInspection('upgradeable', 'verified BYO-owned legacy auto and Core slot migration')
        if (rel == _P + 'dashboard/chat_api/slot_effort.py'
                and slot_patch.is_owned_core_mode_upgrade(text, changed)
                and patch_text(rel, changed) == changed):
            return TransformInspection(
                'upgradeable',
                'verified Core is no longer advertised as a Type; no Crew-owned AST changed',
            )
        if (rel == _P + 'dashboard/chat_api/slot_effort.py'
                and slot_patch.is_owned_facade_effort_upgrade(text, changed)
                and patch_text(rel, changed) == changed):
            return TransformInspection(
                'upgradeable',
                'verified BYO-owned Crew 0.12 facade effort binding repair; Crew AST preserved',
            )
        if (rel == _P + 'dashboard/handlers/agents.py'
                and _previous_owned_rc3_core_model_upgrade(text, changed)):
            return TransformInspection(
                'upgradeable',
                'verified RC3 Core/Auto catalog and resolved-model helpers upgraded',
            )
        if (rel == _P + 'dashboard/handlers/agents.py'
                and _previous_owned_agents_installation(text, changed)):
            return TransformInspection(
                'upgradeable',
                'verified older BYO dashboard model helpers; safe in-place upgrade',
            )
        if (relative.replace('\\', '/') == _P + 'agent_sdk/backends_members.py'
                and _previous_member_capability_installation(text, changed)):
            return TransformInspection(
                'upgradeable',
                'verified older BYO member seam; saved-spec and Worker Kit capability registrations upgraded safely',
            )
        # Do not assume arbitrary partial modifications are BYO-owned.
        return TransformInspection('incompatible','partial BYO source detected: restore pristine Crew before retrying')
    return TransformInspection('clean','source-specific semantic transform ready')
