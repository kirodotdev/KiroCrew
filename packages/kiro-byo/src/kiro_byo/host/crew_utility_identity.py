"""Crew-owned utility purpose travels out of band, never through prompt text."""
from __future__ import annotations
import ast
from .crew_patch_common import PatchError
from . import crew_background_budget as budget

PROMPT = "src/kiro_crew/acp/session_handle_turn.py"
TITLE = "src/kiro_crew/dashboard/chat_title.py"
OWNERS = (PROMPT, TITLE)
MARK = "# kiro_byo: utility identity v1"

DECL = '@trace_surfaces.rooted(trace_surfaces.TRIGGER_BACKGROUND)\nasync def run_bg_oneliner(\n'
DECL_NEW = MARK + '\n_byo_utility_surface = ContextVar("byo_utility_surface", default="")\n\n\n' + DECL
ARG = '    sel_source: str = "bg_oneliner",\n'
ARG_NEW = ARG + '    byo_surface: str = "",\n'
RUN_CALL = 'return await _run(model)'
RUN_CALL_NEW = 'return await _run_scoped(model)'
FALLBACK = 'return await _run(fallback)'
FALLBACK_NEW = 'return await _run_scoped(fallback)'
BOUNDARY = '    # Set when this turn (or its one fallback retry) was refused as too long for\n'
WRAPPER = """    async def _run_scoped(model_to_use: str | None) -> str:
        token = _byo_utility_surface.set(
            (byo_surface or sel_source) if getattr(session, "backend", "") == "kiro-byo" else ""
        )
        try:
            return await _run(model_to_use)
        finally:
            _byo_utility_surface.reset(token)

"""
WIRE = '        return METHOD_PROMPT, params\n'
WIRE_NEW = """        # kiro_byo: utility identity v1
        if getattr(self._runtime, "acp_backend", "") == "kiro-byo":
            from kiro_crew.llm_helpers_parts.background_turns import _byo_utility_surface
            surface = _byo_utility_surface.get()
            if surface:
                params.setdefault("_meta", {}).setdefault("kiro", {})["byoUtilitySurface"] = surface
        return METHOD_PROMPT, params
"""
TITLE_ARG = '        sel_source="chat_title",\n'
TITLE_NEW = TITLE_ARG + '        byo_surface="chat_title_refresh",  # kiro_byo: utility identity v1\n'


def _one(text, old, new):
    if text.count(old) != 1:
        raise PatchError("Crew utility identity anchor moved")
    return text.replace(old, new, 1)


def _function(text, name):
    nodes = [n for n in ast.parse(text).body if isinstance(n, ast.AsyncFunctionDef) and n.name == name]
    if len(nodes) != 1:
        raise PatchError("Crew utility function moved: " + name)
    return ast.get_source_segment(text, nodes[0]) or ""


def _patch_background_v1(text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if MARK not in text and (DECL not in text or BOUNDARY not in text):
        raise PatchError("Crew current utility identity contract missing")
    if MARK in text:
        if text.count(MARK) != 1 or any(text.count(x) != 1 for x in (DECL_NEW, ARG_NEW, RUN_CALL_NEW, FALLBACK_NEW, WRAPPER + BOUNDARY)):
            raise PatchError("partial utility identity patch")
        original = text.replace(DECL_NEW, DECL).replace(ARG_NEW, ARG).replace(RUN_CALL_NEW, RUN_CALL).replace(FALLBACK_NEW, FALLBACK).replace(WRAPPER + BOUNDARY, BOUNDARY)
        if _patch_background_v1(original) != text:
            raise PatchError("utility identity fixed point changed")
        return text
    text = budget.patch_owner(text)
    body = _function(text, 'run_bg_oneliner')
    if 'from contextvars import ContextVar' not in text or 'session.prompt(strip_image_refs(prompt), allow_image=False)' not in body or 'return await _run(fallback)' not in body:
        raise PatchError("Crew utility acquisition/dispatch changed")
    for old, new in ((DECL, DECL_NEW), (ARG, ARG_NEW), (RUN_CALL, RUN_CALL_NEW), (FALLBACK, FALLBACK_NEW), (BOUNDARY, WRAPPER + BOUNDARY)):
        text = _one(text, old, new)
    compile(text, budget.OWNER, 'exec')
    return text


# A separate fixed-point seam, migratable from the 0.10.3 identity-only patch.
TITLE_FAST_MARK = "# kiro_byo: local greeting title v1"
TITLE_FAST_HELPER = r'''# kiro_byo: local greeting title v1
async def _byo_local_greeting_title(state, slot, messages):
    # Only the live BYO harness, not a guessed default or another backend.
    try:
        provider = state.sessions.get_provider(effective_session_key(slot))
        if getattr(getattr(provider, "capabilities", None), "backend", None) != "kiro-byo":
            return ""
    except Exception:
        return ""
    if getattr(slot, "_app", "") or getattr(slot, "linked_session_key", None):
        return ""
    users = [m for m in messages if m.get("role") == "user"]
    if len(users) != 1 or _message_attachment_paths(users[0]):
        return ""
    content = users[0].get("content")
    if not isinstance(content, str) or not re.fullmatch(
        r"(?:hi|hello|hey|你好|您好|嗨|哈喽|哈囉|こんにちは|안녕하세요)[!！。.?？\s]*", content.strip(), re.I
    ):
        return ""
    # Do not replace an already substantial transcript with a greeting label.
    if any(m.get("role") != "user" and m.get("content") for m in messages):
        return ""
    settings = await asyncio.to_thread(_title_call_settings)
    if settings.instructions != DEFAULT_TITLE_INSTRUCTIONS:
        return ""  # Crew's explicit title naming instructions take precedence.
    lang = settings.ui_language.lower().replace("_", "-")
    if lang.startswith(("zh-hant", "zh-tw", "zh-hk", "zh-mo")):
        return "日常問候"
    if lang.startswith("zh"):
        return "日常问候"
    for prefix, title in (("en", "Greeting"), ("ja", "挨拶"), ("ko", "인사")):
        if lang == prefix or lang.startswith(prefix + "-"):
            return title
    if not lang:
        return content.strip().rstrip("!！。.?？").strip()
    return ""


'''
TITLE_FAST_HELPER_V1 = TITLE_FAST_HELPER.replace('    settings = await asyncio.to_thread(_title_call_settings)\n    if settings.instructions != DEFAULT_TITLE_INSTRUCTIONS:\n        return ""  # Crew\'s explicit title naming instructions take precedence.\n    lang = settings.ui_language.lower().replace("_", "-")', '    lang = (await asyncio.to_thread(_ui_language)).lower().replace("_", "-")')
TITLE_AUTO_OLD = '''                title = await _generate_title_via_kiro(
                    state, messages, session_key=effective_session_key(slot)
                )
'''
TITLE_AUTO_NEW = '''                title = await _byo_local_greeting_title(state, slot, messages)
                local_greeting = bool(title)
                if not title:
                    title = await _generate_title_via_kiro(
                        state, messages, session_key=effective_session_key(slot)
                    )
'''
TITLE_SIGNAL_OLD = '''            slot._title_low_signal = _is_low_signal_title(
                summary, messages, slack=is_slack_slot(slot)
            )
            await _persist_title(state, slot, still_current=still_current)
'''
TITLE_SIGNAL_NEW = TITLE_SIGNAL_OLD.replace("= _is_low_signal_title(", "= local_greeting or _is_low_signal_title(")
TITLE_INIT_OLD = "        failed = False\n        try:\n            if user_rate_limit_pauses_background(state.sessions):\n"
TITLE_INIT_NEW = TITLE_INIT_OLD.replace("        failed = False\n", "        failed = False\n        local_greeting = False\n")
# Do not change refresh scheduling: the existing low-signal early refresh can
# still inspect the actual response and update the title if needed.

def _title_fast(text):
    anchor = "async def _maybe_auto_title(state: DashboardState, slot: _ChatSlot) -> None:\n"
    pairs = ((anchor, TITLE_FAST_HELPER + anchor), (TITLE_INIT_OLD, TITLE_INIT_NEW),
             (TITLE_AUTO_OLD, TITLE_AUTO_NEW), (TITLE_SIGNAL_OLD, TITLE_SIGNAL_NEW))
    if TITLE_FAST_MARK in text:
        if TITLE_FAST_HELPER_V1 in text:
            text = _one(text, TITLE_FAST_HELPER_V1, TITLE_FAST_HELPER)
        original = text
        for old, new in pairs:
            original = _one(original, new, old)
        if _title_fast(original) != text:
            raise PatchError("local title fixed point changed")
        return text
    if not all(text.count(old) == 1 for old, _ in pairs):
        raise PatchError("Crew current auto-title contract changed")
    body = _function(text, "_maybe_auto_title")
    if not all(old.rstrip() in body for old, _ in pairs[1:]):
        raise PatchError("local title ownership changed")
    for old, new in pairs:
        text = _one(text, old, new)
    compile(text, TITLE, "exec")
    return text


def _restore_native_title(text):
    """Reverse only the exact previous BYO greeting fast path."""
    if TITLE_FAST_MARK not in text:
        return text
    verified = _title_fast(text)
    anchor = 'async def _maybe_auto_title(state: DashboardState, slot: _ChatSlot) -> None:\n'
    pairs = ((anchor, TITLE_FAST_HELPER + anchor), (TITLE_INIT_OLD, TITLE_INIT_NEW),
             (TITLE_AUTO_OLD, TITLE_AUTO_NEW), (TITLE_SIGNAL_OLD, TITLE_SIGNAL_NEW))
    for old, new in reversed(pairs):
        verified = _one(verified, new, old)
    compile(verified, TITLE, 'exec')
    return verified


_TITLE_PRIORITY_MARK = "# kiro_byo: explicit title admission v1"
_TITLE_PRIORITY_OLD = '        memory_gate=memory_gate,\n        sel_source="chat_title",\n'
_TITLE_PRIORITY_NEW = ('        memory_gate=memory_gate,\n'
                       '        start_priority=__import__("kiro_crew.start_priority", fromlist=["StartPriority"]).StartPriority.FOREGROUND if not memory_gate else __import__("kiro_crew.start_priority", fromlist=["StartPriority"]).StartPriority.BACKGROUND,  # kiro_byo: explicit title admission v1\n'
                       '        sel_source="chat_title",\n')


def _title_explicit_priority(text):
    body = _function(text, '_generate_title_via_kiro')
    if _TITLE_PRIORITY_OLD.rstrip() not in body:
        raise PatchError("Crew explicit title admission moved")
    rendered = _one(text, _TITLE_PRIORITY_OLD, _TITLE_PRIORITY_NEW)
    compile(rendered, TITLE, 'exec')
    return rendered


def patch_owner(relative, text):
    if relative == PROMPT:
        # Migrate the exact previously owned wire block before validating v1.
        normalized = text.replace('\r\n', '\n').replace('\r', '\n')
        if WIRE_DETAIL in normalized:
            original = _one(normalized, WIRE_DETAIL, WIRE_NEW)
            if patch_owner(relative, original) != normalized:
                raise PatchError("utility detail wire fixed point changed")
            return normalized
        return _one(_patch_identity_owner(relative, normalized), WIRE_NEW, WIRE_DETAIL)
    if relative in EXTRA_OWNERS:
        return patch_extra(relative, text)
    if relative == TITLE and _TITLE_PRIORITY_MARK in text:
        original = _one(text, _TITLE_PRIORITY_NEW, _TITLE_PRIORITY_OLD)
        if patch_owner(relative, original) != text:
            raise PatchError("explicit title priority fixed point changed")
        return text
    text = _patch_identity_owner(relative, text)
    return _title_explicit_priority(_restore_native_title(text)) if relative == TITLE else text


def _patch_identity_owner(relative, text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if relative == PROMPT:
        body = _function(text, 'prompt')
        if 'params: dict[str, Any] = {' not in body or '"prompt": prompt_blocks' not in body or 'ACP_BACKEND_KAS' not in body:
            raise PatchError("Crew ACP prompt boundary changed")
        old, new = WIRE, WIRE_NEW
    elif relative == TITLE:
        body = _function(text, '_generate_refreshed_title')
        if 'await run_bg_oneliner(' not in body or 'crew_log_kind="title"' not in body:
            raise PatchError("Crew title refresh boundary changed")
        old, new = TITLE_ARG, TITLE_NEW
    else:
        raise PatchError("unknown utility identity owner")
    if MARK in text:
        if text.count(MARK) != 1 or body.count(new.rstrip()) != 1:
            raise PatchError("partial utility identity wire patch")
        original = text.replace(new, old, 1)
        expected = _patch_identity_owner(relative, original)
        if expected != text:
            raise PatchError("utility identity wire fixed point changed")
        return text
    if body.count(old.rstrip()) != 1:
        raise PatchError("Crew utility owner anchor ambiguous")
    # Replace only inside the proven function, not the initial title generation.
    text = _one(text, body, body.replace(old.rstrip(), new.rstrip(), 1))
    compile(text, relative, 'exec')
    return text




# v2: scoped native task identity, without a new scheduler, prompt inspection or model call.
DETAIL_MARK = "# kiro_byo: scoped utility detail v2"
DETAIL_HELPER = """# kiro_byo: scoped utility detail v2
_byo_utility_detail = ContextVar("byo_utility_detail", default="")


async def _byo_scoped_utility(detail, call, *args, **kwargs):
    token = _byo_utility_detail.set(detail)
    try:
        return await call(*args, **kwargs)
    finally:
        _byo_utility_detail.reset(token)


"""
YIELD_OLD = "        with trace_surfaces.root(trace_surfaces.TRIGGER_BACKGROUND):\n            yield client\n"
YIELD_NEW = """        detail = _byo_utility_detail.get()
        if not detail:
            if task == "consolidation":
                detail = "memory_consolidation"
            elif task in ("skill_dedupe", "skill_merge"):
                detail = task
            elif task.endswith("_auto_title"):
                detail = "external_auto_title"
        token = _byo_utility_surface.set(detail if getattr(client, "backend", "") == "kiro-byo" else "")
        try:
            with trace_surfaces.root(trace_surfaces.TRIGGER_BACKGROUND):
                yield client
        finally:
            _byo_utility_surface.reset(token)
"""
DETAIL_SCOPE_OLD = '(byo_surface or sel_source) if getattr(session, "backend", "") == "kiro-byo" else ""'
DETAIL_SCOPE_NEW = '(byo_surface or _byo_utility_detail.get() or sel_source) if getattr(session, "backend", "") == "kiro-byo" else ""'


def _patch_background_v2(text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = budget.migrate_deadline(text)
    pairs = ((DECL_NEW, DETAIL_HELPER + DECL_NEW), (YIELD_OLD, YIELD_NEW), (DETAIL_SCOPE_OLD, DETAIL_SCOPE_NEW))
    if DETAIL_MARK in text:
        original = text
        for old, new in reversed(pairs):
            original = _one(original, new, old)
        if _patch_background_v2(original) != text:
            raise PatchError("utility detail fixed point changed")
        return text
    text = _patch_background_v1(text)
    if MARK not in text or YIELD_OLD not in text:
        raise PatchError("Crew current scoped utility contract missing")
    for old, new in pairs:
        text = _one(text, old, new)
    compile(text, budget.OWNER, 'exec')
    return text


# Operational failure only: preserve Crew's exception, fallback and cleanup.
# No prompts, user/session identifiers, model ids or error text enter this log.
BG_FAILURE_MARK = "# kiro_byo: background failure visibility v1"
BG_FAILURE_OLD = "    except BaseException as exc:\n        overflowed = is_context_overflow_error(exc)\n        raise\n"
BG_FAILURE_NEW = """    except BaseException as exc:
        overflowed = is_context_overflow_error(exc)
        # kiro_byo: background failure visibility v1
        if isinstance(exc, Exception) and getattr(session, "backend", "") == "kiro-byo":
            logger.warning("BYO background execution failed: %s", type(exc).__name__)
        raise
"""
BG_ACQUIRE_OLD = "    session = await sessions.get_bg_session(start_priority=start_priority)\n"
BG_ACQUIRE_NEW = """    try:
        session = await sessions.get_bg_session(start_priority=start_priority)
    except Exception as exc:
        # The configured backend is only a diagnostic hint, not authorization.
        try:
            read_backend = getattr(sessions, "_configured_bg_backend_raw", None)
            if callable(read_backend) and read_backend() == "kiro-byo":
                logger.warning("BYO background session acquisition failed: %s", type(exc).__name__)
        except Exception:
            pass
        raise
"""


def _patch_background_visibility(text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    pairs = ((BG_ACQUIRE_OLD, BG_ACQUIRE_NEW), (BG_FAILURE_OLD, BG_FAILURE_NEW))
    if BG_FAILURE_MARK in text:
        original = text
        for old, new in reversed(pairs):
            original = _one(original, new, old)
        if _patch_background_visibility(original) != text:
            raise PatchError("background failure visibility fixed point changed")
        return text
    text = _patch_background_v2(text)
    for old, new in pairs:
        text = _one(text, old, new)
    compile(text, budget.OWNER, 'exec')
    return text


# Crew owns session acquisition, permission checks, prompt streaming and cleanup.
# These changes only make the model choice explicit on its existing ACP path.
MODEL_OWNER = "src/kiro_crew/acp/session_handle_model_selection.py"
STREAM_OWNER = "src/kiro_crew/llm_helpers_parts/turn_stream.py"
MODEL_MARK = "# kiro_byo: exact native model acknowledgement v1"
BG_MODEL_MARK = "# kiro_byo: concrete native utility selection v1"


def actual_byo_backend(client):
    # Ephemeral handles expose backend; persistent AcpProvider exposes capabilities.
    direct = getattr(client, "backend", None)
    if isinstance(direct, str) and direct:
        return direct == "kiro-byo"
    return getattr(getattr(client, "capabilities", None), "backend", None) == "kiro-byo"


def load_native_utility_catalog():
    """Use Crew's app-owned catalogue, not ambient gateway import provenance."""
    from ..config import load_catalog_config
    from ..paths import use_app_home
    from pathlib import Path
    from kiro_crew.acp.harness.kiro_byo import KiroByoHarness
    home = Path(KiroByoHarness._installed_app_home())
    with use_app_home(home):
        return load_catalog_config(home / "config" / "providers.json")


async def select_native_utility_model(client, requested):
    """Set an explicit utility pin on the existing host session, never a fallback.

    A caller-specific concrete pin wins; otherwise use the live Crew background
    role, not the previously served model on a recycled conversation. A missing
    or invalid pin is a refusal before the prompt, not a billable default.
    """
    import asyncio
    from .crew_linkage import explicit_background_model
    from ..protocol import parse_type_selection
    pin = explicit_background_model(requested)
    if not pin:
        from kiro_crew.config.loader import KiroCrewConfig
        pin = explicit_background_model(await asyncio.to_thread(
            lambda: KiroCrewConfig.load().agent.resolve_model("background")))
    if not pin or parse_type_selection(pin) is not None:
        raise RuntimeError("Select a concrete BYO background model in Crew settings")
    # The same live host setter used by interactive sessions; its BYO branch
    # accepts only an acknowledged selection, with no alternate spelling ladder.
    canonical = pin
    if getattr(client, "served_model", "") != pin:
        # Resolve legacy raw identities before Crew's advertised-model gate.
        # The exact public identity is never normalized or substituted.
        cfg = await asyncio.to_thread(load_native_utility_catalog)
        resolved = cfg.resolve_model(pin)
        if resolved is None:
            raise RuntimeError("BYO utility model is unavailable or ambiguous; select a concrete model")
        canonical = cfg.public_model_id(resolved[1])
        if getattr(client, "served_model", "") != canonical or getattr(client, "model_pin_refused", ""):
            await client.set_model(canonical)
    served = str(getattr(client, "served_model", "") or "")
    if served != canonical or parse_type_selection(served) is not None or getattr(client, "model_pin_refused", ""):
        raise RuntimeError("BYO utility model was not acknowledged by the ACP session")
    return served


_BG_DRIVE_OLD = '        if model_to_use and set_model is not None:\n'
_BG_DRIVE_NEW = '        # kiro_byo: concrete native utility selection v1\n        from kiro_byo.host.crew_utility_identity import actual_byo_backend, select_native_utility_model\n        if actual_byo_backend(session):\n            await select_native_utility_model(session, model_to_use)\n        elif model_to_use and set_model is not None:\n'
_BG_RETRY_OLD = 'if rejected and not strict_model and retry_rejected_model\n'
_BG_RETRY_NEW = 'if rejected and not strict_model and retry_rejected_model and getattr(session, "backend", "") != "kiro-byo"\n'
_BG_SCOPE_OLD = '        token = _byo_utility_surface.set(detail if getattr(client, "backend", "") == "kiro-byo" else "")\n'
_BG_SCOPE_NEW = '        from kiro_byo.host.crew_utility_identity import actual_byo_backend, select_native_utility_model\n        if actual_byo_backend(client) and resolved_agent == BACKGROUND_AGENT:\n            await select_native_utility_model(client, None)\n        token = _byo_utility_surface.set(detail if actual_byo_backend(client) else "")\n'


def _owned_pairs(text, pairs, mark):
    """Exact reversible migrations only; reject ambiguous upstream edits."""
    if mark in text:
        original = text
        for old, new in reversed(pairs):
            original = _one(original, new, old)
        if _owned_pairs(original, pairs, mark) != text:
            raise PatchError("native BYO model contract fixed point changed")
        return text
    for old, new in pairs:
        text = _one(text, old, new)
    return text


def patch_background(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    pairs = ((_BG_DRIVE_OLD, _BG_DRIVE_NEW), (_BG_RETRY_OLD, _BG_RETRY_NEW), (_BG_SCOPE_OLD, _BG_SCOPE_NEW))
    if BG_MODEL_MARK in text:
        # Verify both the old utility identity and the new exact model seam.
        original = text
        for old, new in reversed(pairs):
            original = _one(original, new, old)
        if patch_background(original) != text:
            raise PatchError("native background model fixed point changed")
        return text
    text = _patch_background_visibility(text)
    text = _owned_pairs(text, pairs, BG_MODEL_MARK)
    compile(text, budget.OWNER, "exec")
    return text


_MODEL_RESOLVE_OLD = '    if self._runtime.acp_backend == ACP_BACKEND_KAS and model_id == DEFAULT_MODEL:\n        # KAS advertises no list for ``auto`` to be found in, and ``auto`` is what\n'
_MODEL_RESOLVE_NEW = '    # kiro_byo: exact native model acknowledgement v1\n    if self._runtime.acp_backend == "kiro-byo":\n        # BYO\'s ACP server owns identity resolution and per-session scope.\n        # Never peel qualifiers, fold case/dots, or select a substitute here.\n        resolved = model_id or ""\n    elif self._runtime.acp_backend == ACP_BACKEND_KAS and model_id == DEFAULT_MODEL:\n        # KAS advertises no list for ``auto`` to be found in, and ``auto`` is what\n'
_MODEL_STRICT_OLD = '        applied = await self._push_model_config_option(resolved, strict=False)\n'
_MODEL_STRICT_NEW = '        applied = await self._push_model_config_option(resolved, strict=backend == "kiro-byo")\n'
_MODEL_PUSH_OLD = '    for cand in AcpClient._model_config_candidates(model_id):\n'
_MODEL_PUSH_NEW = '    if self._runtime.acp_backend == "kiro-byo":\n        # A single exact request; BYO returns the canonical currentValue.\n        await self.set_config_option(MODEL_CONFIG_ID, model_id)\n        current = next((row.get("currentValue") for row in self._config_options\n                        if isinstance(row, dict) and row.get("id") == MODEL_CONFIG_ID), None)\n        if not isinstance(current, str) or not current:\n            raise AcpRuntimeError("BYO did not acknowledge the model selection")\n        return current\n    for cand in AcpClient._model_config_candidates(model_id):\n'
_MODEL_START_OLD = '    if not configured_model or configured_model == DEFAULT_MODEL:\n        return None\n    # Withhold a model this account cannot run rather than sending it.\n'
_MODEL_START_NEW = '    if backend == "kiro-byo":\n        # Lite and knowledge have their own authoritative role envelope in\n        # session/new|load. A provider startup\'s generic chat default must not\n        # overwrite it. Per-call utility overrides are applied later, explicitly.\n        if getattr(handle, "active_agent", "") in {"kirocrew-lite", "kirocrew-knowledge"}:\n            return None\n        if not configured_model or configured_model == DEFAULT_MODEL:\n            return None\n        started = time.monotonic()\n        await handle.set_model(configured_model)\n        if getattr(handle, "model_pin_refused", ""):\n            raise AcpRuntimeError("BYO configured model was refused; select a valid model")\n        return (time.monotonic() - started) * 1000.0\n    if not configured_model or configured_model == DEFAULT_MODEL:\n        return None\n    # Withhold a model this account cannot run rather than sending it.\n'


def patch_model_owner(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    pairs = ((_MODEL_RESOLVE_OLD, _MODEL_RESOLVE_NEW), (_MODEL_STRICT_OLD, _MODEL_STRICT_NEW),
             (_MODEL_PUSH_OLD, _MODEL_PUSH_NEW), (_MODEL_START_OLD, _MODEL_START_NEW))
    rendered = _owned_pairs(text, pairs, MODEL_MARK)
    for name in ("set_model", "apply_configured_model", "_push_model_config_option"):
        _function(rendered, name)
    compile(rendered, MODEL_OWNER, "exec")
    return rendered


# These are exact native caller seams; labels describe actual calls, not imagined
# separate charges for each generated field in a combined JSON result.
EXTRA_PATCHES = {
    "src/kiro_crew/dashboard/chat_title_explicit.py": (
        ('        title = await _generate_title_via_kiro(\n',
         '        from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility, _byo_utility_detail\n        title = await _byo_scoped_utility(_byo_utility_detail.get() or "chat_title_explicit", _generate_title_via_kiro,  # kiro_byo: explicit title identity\n'),
        ('    title = await generate_manual_title(state, slot)\n',
         '    from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility\n    title = await _byo_scoped_utility("chat_title_regenerate", generate_manual_title, state, slot)  # kiro_byo: title route identity\n'),),
    "src/kiro_crew/decisions/gate.py": (
        ('                return await oracle.ask(state, questions)\n',
         '                if lane == LANE_LLM:  # kiro_byo: native decision identity\n                    from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility\n                    return await _byo_scoped_utility("native_decision_" + point.replace(".", "_"), oracle.ask, state, questions)\n                answer = await oracle.ask(state, questions)\n                return answer\n'),),
    "src/kiro_crew/memory_dream.py": (
        ('        if member:\n            return await call(prompt, memory_store=store_name)\n        return await call(prompt)\n',
         '        from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility\n        if member:\n            return await _byo_scoped_utility("memory_dream_merge", call, prompt, memory_store=store_name)  # kiro_byo: dream identity\n        return await _byo_scoped_utility("memory_dream_merge", call, prompt)\n'),),
    "src/kiro_crew/history_consolidation_skills.py": (
        ('        result = await self._call_llm(prompt)\n',
         '        from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility\n        result = await _byo_scoped_utility("skill_detection", self._call_llm, prompt)  # kiro_byo: skill detail v2\n'),),
    "src/kiro_crew/history_consolidation_pass.py": (
        ('                    return await self._call_llm(prompt, session_key=key, **label_kw)\n',
         '                    from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility\n                    return await _byo_scoped_utility("memory_kind_label", self._call_llm, prompt, session_key=key, **label_kw)  # kiro_byo: label detail v2\n'),
        ('            quote_run = await _tier_policy.gather_quotes(\n                tier_input,\n',
         '            from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility\n            quote_run = await _byo_scoped_utility("memory_lesson_quotes", _tier_policy.gather_quotes,  # kiro_byo: quote detail v2\n                tier_input,\n')),
    "src/kiro_crew/knowledge/ingestion.py": (
        ('            response = await self.extractor._pool.send(prompt, timeout=30.0)\n',
         '            from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility\n            response = await _byo_scoped_utility("knowledge_source_summary", self.extractor._pool.send, prompt, timeout=30.0)  # kiro_byo: knowledge detail v2\n'),),
    "src/kiro_crew/dashboard/handlers/member_export.py": (
        ('        return await stream_and_collect(\n            provider,\n            prompt,\n',
         '        from kiro_crew.llm_helpers_parts.background_turns import _byo_scoped_utility\n        return await _byo_scoped_utility("member_lessons_export", stream_and_collect,  # kiro_byo: export detail v2\n            provider,\n            prompt,\n'),),
}
EXTRA_OWNERS = tuple(EXTRA_PATCHES)


def _patch_extra_identity(relative, text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    pairs = EXTRA_PATCHES[relative]
    if any(new in text for _, new in pairs):
        original = text
        for old, new in reversed(pairs):
            original = _one(original, new, old)
        if _patch_extra_identity(relative, original) != text:
            raise PatchError("utility detail caller fixed point changed")
        return text
    for old, new in pairs:
        text = _one(text, old, new)
    compile(text, relative, 'exec')
    return text

_EXPLICIT_OWNER = "src/kiro_crew/dashboard/chat_title_explicit.py"
_EXPLICIT_FAILURE_MARK = "# kiro_byo: explicit title failure v1"
_EXPLICIT_FAILURE_OLD = '    except Exception:\n        logger.debug("Title generation failed for slot %s", slot.key, exc_info=True)\n'
_EXPLICIT_FAILURE_NEW = ('    except Exception as exc:\n'
                         '        # kiro_byo: explicit title failure v1\n'
                         '        from kiro_byo.host.crew_utility_identity import configured_byo_background, NativeTitleFailure\n'
                         '        if configured_byo_background(state.sessions):\n'
                         '            raise NativeTitleFailure("BYO title generation failed; check the concrete background model and Crew logs") from exc\n'
                         '        logger.debug("Title generation failed for slot %s", slot.key, exc_info=True)\n')
_EXPLICIT_ROUTE_OLD = '    title = await _byo_scoped_utility("chat_title_regenerate", generate_manual_title, state, slot)  # kiro_byo: title route identity\n'
_EXPLICIT_ROUTE_NEW = ('    from kiro_byo.host.crew_utility_identity import NativeTitleFailure\n'
                       '    try:\n'
                       '    ' + _EXPLICIT_ROUTE_OLD +
                       '    except NativeTitleFailure as exc:\n'
                       '        return web.json_response({"ok": False, "error": str(exc), "title": ""}, status=503)\n')


class NativeTitleFailure(RuntimeError):
    """An explicit BYO titling request failed, not a successful heuristic title."""


def configured_byo_background(sessions):
    try:
        read = getattr(sessions, "_configured_bg_backend_raw", None)
        return callable(read) and read() == "kiro-byo"
    except Exception:
        return False


def patch_extra(relative, text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if relative != _EXPLICIT_OWNER:
        return _patch_extra_identity(relative, text)
    pairs = ((_EXPLICIT_FAILURE_OLD, _EXPLICIT_FAILURE_NEW), (_EXPLICIT_ROUTE_OLD, _EXPLICIT_ROUTE_NEW))
    if _EXPLICIT_FAILURE_MARK in text:
        original = text
        for old, new in reversed(pairs):
            original = _one(original, new, old)
        if patch_extra(relative, original) != text:
            raise PatchError("explicit title failure fixed point changed")
        return text
    text = _patch_extra_identity(relative, text)
    for old, new in pairs:
        text = _one(text, old, new)
    compile(text, relative, 'exec')
    return text

WIRE_DETAIL = WIRE_NEW.replace("import _byo_utility_surface", "import _byo_utility_surface, _byo_utility_detail").replace("surface = _byo_utility_surface.get()", "surface = _byo_utility_surface.get() or _byo_utility_detail.get()")


STREAM_OWNER = "src/kiro_crew/llm_helpers_parts/turn_stream.py"
_STREAM_MARK = "# kiro_byo: no native model substitution v1"

def patch_stream_owner(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    old = "                model_fallback\n"
    new = (old + "                # kiro_byo: no native model substitution v1\n"
           '                and not __import__("kiro_byo.host.crew_utility_identity", fromlist=["actual_byo_backend"]).actual_byo_backend(provider)\n')
    rendered = _owned_pairs(text, ((old, new),), _STREAM_MARK)
    compile(rendered, STREAM_OWNER, "exec")
    return rendered


# Only native destroy() of a one-shot lite handle opts into record deletion.
# The ordinary close/load path and kept subagent transcripts are untouched.
LIFECYCLE_OWNER = "src/kiro_crew/acp/session_handle_lifecycle.py"
REGISTRY_OWNER = "src/kiro_crew/acp/runtime_session_registry.py"
RUNTIME_CONTRACT_OWNER = "src/kiro_crew/acp/session_handle_runtime_contract.py"
TEARDOWN_OWNERS = (LIFECYCLE_OWNER, REGISTRY_OWNER, RUNTIME_CONTRACT_OWNER)
_TEARDOWN_MARK = "# kiro_byo: disposable lite record v1"
_DESTROY_OLD = "        else:\n            await self._runtime.terminate_session(self._session_id)\n    finally:\n"
_DESTROY_NEW = ("        else:\n"
                "            if (self._runtime.acp_backend == 'kiro-byo'\n"
                "                    and getattr(self, 'active_agent', '') == 'kirocrew-lite'\n"
                "                    and not getattr(self, 'keep_transcript', False)):\n"
                "                # kiro_byo: disposable lite record v1\n"
                "                await self._runtime.terminate_session(self._session_id, discard_record=True)\n"
                "            else:\n"
                "                await self._runtime.terminate_session(self._session_id)\n"
                "    finally:\n")
_CLEANUP_OLD = '    delete_record = _disposable_record_delete(self._runtime.acp_backend)\n'
_CLEANUP_NEW = ('    if self._runtime.acp_backend == "kiro-byo":\n'
                '        return  # BYO never owns kiro-cli transcript files.\n' + _CLEANUP_OLD)
_TERMINATE_OLD = 'async def terminate_session(self: AcpRuntime, session_id: str) -> None:\n'
_TERMINATE_NEW = 'async def terminate_session(self: AcpRuntime, session_id: str, *, discard_record: bool = False) -> None:  # kiro_byo: disposable lite record v1\n'
_TERMINATE_WIRE_OLD = '                        policy.method,\n                        {"sessionId": session_id},\n                        timeout=_TERMINATE_TIMEOUT,\n'
_TERMINATE_WIRE_NEW = '                        "session/delete" if discard_record and self.acp_backend == "kiro-byo" else policy.method,\n                        {"sessionId": session_id},\n                        timeout=_TERMINATE_TIMEOUT,\n'
_CONTRACT_OLD = '    async def terminate_session(self, session_id: str) -> None: ...\n'
_CONTRACT_NEW = '    async def terminate_session(self, session_id: str, *, discard_record: bool = False) -> None: ...  # kiro_byo: disposable lite record v1\n'


def patch_teardown_owner(relative, text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if relative == LIFECYCLE_OWNER:
        pairs = ((_DESTROY_OLD, _DESTROY_NEW), (_CLEANUP_OLD, _CLEANUP_NEW))
    elif relative == REGISTRY_OWNER:
        pairs = ((_TERMINATE_OLD, _TERMINATE_NEW), (_TERMINATE_WIRE_OLD, _TERMINATE_WIRE_NEW))
    elif relative == RUNTIME_CONTRACT_OWNER:
        pairs = ((_CONTRACT_OLD, _CONTRACT_NEW),)
    else:
        raise PatchError("unknown native disposal owner")
    rendered = _owned_pairs(text, pairs, _TEARDOWN_MARK)
    compile(rendered, relative, 'exec')
    return rendered


CONTROL_WIRE_OWNER = "src/kiro_crew/acp/runtime_wire.py"
_CONTROL_MARK = "# kiro_byo: control timeout provenance v1"
_CONTROL_OLD = '        logger.warning(\n            "acp_startup_stage stage=%s outcome=timeout timeout_method=%s "\n'
_CONTROL_NEW = ('        # kiro_byo: control timeout provenance v1\n'
                '        if self.recording_allowed:\n'
                '            logger.warning("acp_control_provenance harness=%s pid=%s method=%s",\n'
                '                           self.acp_backend, getattr(self._process, "pid", None), method)\n'
                '            if self.acp_backend == "kiro-byo":\n'
                '                import re\n'
                '                pid = getattr(self._process, "pid", None)\n'
                '                patterns = (rf"bootstrap pid={pid} harness=kiro-byo",\n'
                '                            rf"imports pid={pid} elapsed_ms=[0-9]+[.][0-9]+",\n'
                '                            rf"ready pid={pid} parent_pid=[0-9]+ harness=kiro-byo init_ms=[0-9]+[.][0-9]+",\n'
                '                            rf"control pid={pid} method=(?:initialize|_kiro/configuration/getState) elapsed_ms=[0-9]+[.][0-9]+")\n'
                '                for line in self._stderr_lines[-20:]:\n'
                '                    if any(re.fullmatch(r"\\[kiro-byo timing\\] " + p, line) for p in patterns):\n'
                '                        logger.warning("acp_control_stage %s", line)\n'
                + _CONTROL_OLD)

def patch_control_wire(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    rendered = _owned_pairs(text, ((_CONTROL_OLD, _CONTROL_NEW),), _CONTROL_MARK)
    compile(rendered, CONTROL_WIRE_OWNER, "exec")
    return rendered
