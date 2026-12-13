"""Shared data-only specialist receipt vocabulary. No execution or observation."""
from .media_contracts import MEDIA_TASKS

TOOL_TASKS = {
    "generate_image": "image_generation",
    "transcribe_audio": "transcription",
    "synthesize_speech": "speech_synthesis",
    "video_task": "video_generation",
    "extract_structured": "information_extraction",
    "consult_text": "text_generation",
    "analyze_image": "ocr_document_understanding",
}
# Single contract for the ability drawer, per-turn native tool evidence and
# model-scoped aggregate. One Crew tool can implement multiple task categories.
TASK_TOOL_PAIRS = (
    ("image_generation", "generate_image"),
    ("transcription", "transcribe_audio"),
    ("speech_synthesis", "synthesize_speech"),
    ("video_generation", "video_task"),
    ("embedding", "semantic_search"),
    ("rerank", "semantic_search"),
    ("information_extraction", "extract_structured"),
    ("text_generation", "consult_text"),
    ("ocr_document_understanding", "analyze_image"),
    ("multimodal_understanding", "analyze_image"),
    *((task, "media_specialist") for task in MEDIA_TASKS),
)
TASK_TO_TOOL = dict(TASK_TOOL_PAIRS)
SPECIALIST_TOOLS = frozenset(TASK_TO_TOOL.values())

VIDEO_ACTIONS = frozenset({"submit", "status", "reconcile", "cancel", "download"})
# Input integrity constraints are not provider parameters or regeneration nonces.
INPUT_DIGEST_RECEIPTS = {
    "analyze_image": "image_sha256",
    "transcribe_audio": "audio_sha256",
    "media_specialist": "input_sha256",
    "video_task": "reference_image_sha256",
}


# Exactly the states the existing evidence projection can emit for a task.
# The runtime aggregator uses the SAME contract rather than accepting an
# unrelated task's success label from an imported/corrupt local trace.
_UNCERTAIN_STATES = frozenset({"unconfirmed", "interrupted_unknown"})
TASK_RESULT_STATES = {
    "image_generation": _UNCERTAIN_STATES | {"output_reported_saved"},
    **{task: _UNCERTAIN_STATES | {"output_reported_saved"} for task in MEDIA_TASKS},
    "transcription": _UNCERTAIN_STATES | {"text_reported_returned"},
    "text_generation": _UNCERTAIN_STATES | {"text_reported_returned"},
    "speech_synthesis": _UNCERTAIN_STATES | {"output_reported_saved"},
    "video_generation": _UNCERTAIN_STATES | {
        "output_reported_saved", "submitted_pending", "remote_reported_complete",
        "remote_reported_cancelled", "remote_pending", "existing_result",
        "duplicate_blocked", "listed_only",
    },
    "embedding": _UNCERTAIN_STATES | {"scores_reported"},
    "rerank": _UNCERTAIN_STATES | {"scores_reported"},
    "information_extraction": _UNCERTAIN_STATES | {"schema_validated_returned"},
    "ocr_document_understanding": _UNCERTAIN_STATES | {"text_reported_returned"},
    "multimodal_understanding": _UNCERTAIN_STATES | {"text_reported_returned"},
}
RESULT_STATES = frozenset().union(*TASK_RESULT_STATES.values())

# Evidence level for a WHOLE turn, not a per-tool success verdict.
# An async remote "completed" status without locally verified output is still
# pending. Content quality and human acceptance are always separate.
_OUTPUT_STATES = frozenset({"output_reported_saved", "existing_result", "scores_reported",
                            "schema_validated_returned", "text_reported_returned"})
_PENDING_STATES = frozenset({"submitted_pending", "remote_reported_complete", "remote_pending"})




def capability_snapshot(tools):
    """Bounded data-only summary of already projected tools, never a grant."""
    specialists, modes, host_visible = {}, set(), False
    variants = {
        'media_specialist': ('task', MEDIA_TASKS),
        'semantic_search': ('mode', {'embedding', 'rerank', 'hybrid'}),
        'consult_text': ('task', {'text_generation', 'translation_summarization', 'code_generation'}),
        'analyze_image': ('mode', {'describe', 'ocr'}),
        'read': ('mode', {'document', 'format', 'media', 'package'}),
    }
    for tool in tools:
        fn = tool.get('function') if isinstance(tool, dict) else None
        if not isinstance(fn, dict) or not isinstance(fn.get('name'), str):
            continue
        name = fn['name']
        if name.startswith('mcp__'):
            host_visible = True
        elif name in variants:
            field, allowed = variants[name]
            parameters = fn.get('parameters')
            props = parameters.get('properties') if isinstance(parameters, dict) else None
            node = props.get(field) if isinstance(props, dict) else None
            values = node.get('enum') if isinstance(node, dict) else None
            choices = sorted({v for v in values if isinstance(v, str) and v in allowed}) if isinstance(values, list) else []
            if name == 'read':
                modes.update(choices)
            elif choices:
                specialists[name] = choices
        elif name in TOOL_TASKS:
            specialists[name] = [TOOL_TASKS[name]]
    return {'specialists': dict(sorted(specialists.items())), 'format_read_modes': sorted(modes), 'host_tools_visible': host_visible}


def capability_execution_context(tools):
    snapshot = capability_snapshot(tools)
    modes, specialists = snapshot['format_read_modes'], snapshot['specialists']
    if not (modes or specialists or snapshot['host_tools_visible']):
        return ''
    lines = ['Capability guidance (visibility only, not approval): Prefer adequate native model capabilities. Choose projected tools when they add needed capability or evidence. Crew owns host tools, permissions and orchestration. Never use another route to bypass a refusal or repeat uncertain side effects.']
    if modes:
        lines.append('Available Format paths: ' + ', '.join(f'read(mode={mode})' for mode in modes) + '. Preserve original media for a compatible model when useful; document previews can lose layout or formulas. Do not claim unsupported conversions or edits.')
    if specialists:
        lines.append('Projected specialist functions: ' + '; '.join(f'{name}: {", ".join(tasks)}' for name, tasks in specialists.items()) + '. Use when useful, not mandatory delegation. External uploads, fees and writes remain subject to existing approval and exact schemas.')
    return '\n'.join(lines)
