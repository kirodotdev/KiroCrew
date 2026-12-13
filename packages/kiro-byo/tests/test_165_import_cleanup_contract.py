"""Small, auditable import-only cleanup contract (0.7.3 same-version revision)."""
from __future__ import annotations

import ast
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
UNUSED = {
    'config': {'os'},
    'models.connection_health_store': {'os'},
    'acp.acp_preflight': {'os'},
    'session.durable_runs': {'os'},
    'host.integration_recovery': {'json', 'os'},
    # replace now has real readers in the relocated immutable SSV overlay.
    'code_intelligence': {'Iterable'},
    'host.crew_patch_common': {'Callable'},
    'acp.acp_worker': {'Sequence'},
    'provider_catalog': {'Iterable'},
    'providers.anthropic_messages': {'socket'},
    'providers.cohere_v2': {'socket'},
    'providers.xiaomi_mimo': {'Callable', 'ChatTurn'},
    'providers.qwen_chat': {'Callable', 'ChatTurn'},
    'providers.zhipu_chat': {'Callable', 'ChatTurn'},
    'providers.moonshot_chat': {'Callable', 'ChatTurn'},
    'providers.registry': {'_verified_qwen_workspace_url'},
    'specialized_retrieval': {'_NoRedirect'},
}


def imported_names(tree: ast.Module) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module == '__future__':
                continue
            found.update(alias.asname or alias.name.split('.')[0] for alias in node.names)
    return found


def test_unused_imports_removed_without_rewriting_functions():
    # Those were plain import bindings with no runtime readers in their modules.
    for module, names in UNUSED.items():
        source = CORE / 'src/kiro_byo' / (module.replace('.', '/') + '.py')
        tree = ast.parse(source.read_text(encoding='utf-8'))
        assert not (imported_names(tree) & names), module


def test_public_and_legacy_provider_shims_still_present():
    # Ruff F401 alone cannot distinguish a re-export from unused code.
    from kiro_byo.cardinal.system import Cardinal, CardinalSystem
    from kiro_byo.providers import moonshot_chat, qwen_chat, xiaomi_mimo, zhipu_chat

    assert Cardinal is CardinalSystem
    assert all(callable(getattr(xiaomi_mimo, x)) for x in ('_endpoint', '_headers', '_messages'))
    for module in (moonshot_chat, qwen_chat, zhipu_chat):
        assert callable(module._messages)
    package = ast.parse((CORE / 'backend/routes.py').read_text(encoding='utf-8'))
    assert any(isinstance(n, ast.FunctionDef) and n.name == '__getattr__' for n in package.body)
    preview = (CORE / 'backend/_preview_dependencies.py').read_text(encoding='utf-8')
    assert 'PREVIEW_EXPORTS' in preview
