"""Discovery only needs existence, not executor imports or candidate lists."""
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.native_specs import NativeRuntimePolicy, available_native_tool_specs
from kiro_byo import specialist_router


def config(n=100):
    models = tuple(ModelSpec('p', 'P', str(i), str(i), task_types=('image_generation',),
        input_modalities=('text',), output_modalities=('image',),
        active_profile=(('api_mode', 'image'),)) for i in range(n))
    return KiroByoConfig((ProviderSpec('p', 'P', 'openai-compatible',
        'https://example.invalid/v1', '', models),), tool_only=True)


def test_catalogue_stops_at_first_image_binding():
    cfg = config()
    original = specialist_router.specialist_protocol
    with patch.object(specialist_router, 'specialist_protocol', wraps=original) as calls:
        specs = available_native_tool_specs(NativeRuntimePolicy(False, ()), tree_sitter_ok=False, config=cfg)
    assert 'generate_image' in {s.name for s in specs}
    assert sum(c.args[2] == 'image_generation' for c in calls.call_args_list) == 1


def test_discovery_does_not_import_wire_executors():
    source = Path(__file__).resolve().parents[1] / 'src'
    code = '''
import sys
sys.path.insert(0, sys.argv[1])
from kiro_byo.config import KiroByoConfig
from kiro_byo.native_specs import NativeRuntimePolicy, available_native_tool_specs
available_native_tool_specs(NativeRuntimePolicy(False, ()), tree_sitter_ok=False, config=KiroByoConfig(()))
for name in ('audio', 'images', 'speech', 'video'):
    assert 'kiro_byo.specialized_' + name not in sys.modules, name
'''
    subprocess.run([sys.executable, '-c', code, str(source)], check=True, timeout=15)


def test_wire_existence_preserves_admission():
    cfg = config(3)
    for task in ('image_generation', 'transcription', 'speech_synthesis', 'video_generation', 'embedding', 'rerank', 'music_generation'):
        assert specialist_router.has_specialist(cfg, task) == bool(specialist_router.specialist_candidates(cfg, task))


def test_discovery_does_not_import_chat_executors():
    source = Path(__file__).resolve().parents[1] / 'src'
    code = '''
import sys
sys.path.insert(0, sys.argv[1])
from kiro_byo.config import KiroByoConfig
from kiro_byo.native_specs import NativeRuntimePolicy, available_native_tool_specs
available_native_tool_specs(NativeRuntimePolicy(False, ()), tree_sitter_ok=False, config=KiroByoConfig(()))
for name in ('vision', 'structured', 'text'):
    assert 'kiro_byo.specialized_' + name not in sys.modules, name
'''
    subprocess.run([sys.executable, '-c', code, str(source)], check=True, timeout=15)


def test_chat_discovery_stops_at_first_eligible_model():
    from kiro_byo.cardinal import cardinal_capability
    models = tuple(ModelSpec('p', 'P', str(i), str(i),
        task_types=('multimodal_understanding', 'information_extraction', 'text_generation'),
        input_modalities=('text', 'image'), output_modalities=('text',),
        agent_candidate=False, tool_use=False,
        active_profile=(('api_mode', 'chat'), ('structured_outputs', True))) for i in range(100))
    cfg = KiroByoConfig((ProviderSpec('p', 'P', 'openai-compatible',
        'https://example.invalid/v1', '', models),), tool_only=True)
    with patch.object(cardinal_capability, 'specialist_chat_admission', wraps=cardinal_capability.specialist_chat_admission) as calls:
        specs = available_native_tool_specs(NativeRuntimePolicy(False, ()), tree_sitter_ok=False, config=cfg)
    assert {'analyze_image','extract_structured','consult_text'} <= {s.name for s in specs}
    assert len(calls.call_args_list) == 3
