"""Seven-form fix, layer 1: capability-derived soft priors.

Covers the design doc assertion list (七形态治本_第一层设计方案_待实施.md section 4)
plus the hard red line the user added mid-implementation: model SELECTION is a
pure local, zero-API-call computation. Synthetic configs only; no provider API
calls are made anywhere in this file.

Assertions:
 1. No hand-filled q/s/e, pool HAS declared capability differences -> the seven
    forms do NOT all collapse to a single model (>= 2 distinct models chosen).
 2. An image task lands on a model that declares the image input modality.
 3. A hand-filled routing_quality overrides the derived prior (手填优先).
 4. A pure-text, capability-identical pool stays stable and deterministic
    (collapse is allowed and MUST not raise; 数据兼容老用户没填).
 5. A code/agent task prefers tool_use=True + reasoning_supported=True models.
 6. Routing/scoring triggers NO real model call: urllib network is poisoned and
    route_model still returns a decision (零 API 调用、零额度消耗).
"""
from kiro_byo import secure_http
import json
import urllib.request
from pathlib import Path

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.cardinal import mode_router as router
from kiro_byo.cardinal.mode_router import route_model, _derived_priors, _model_priors
from kiro_byo.policy_packs import parse_policy_pack


_ROOT = Path(__file__).resolve().parents[2]

FORMS = [("tiga", t) for t in ("sky", "multi", "power", "glitter")] + \
        [("dyna", t) for t in ("miracle", "flash", "strong")]


def _packs():
    return {
        name: parse_policy_pack(
            json.loads((_ROOT / name.capitalize() / "policy.json").read_text(encoding="utf-8-sig")))
        for name in ("tiga", "dyna")
    }


@pytest.fixture(autouse=True)
def _real_packs(monkeypatch):
    packs = _packs()
    monkeypatch.setattr(router, "get_policy_pack", lambda ident: packs.get(str(ident or "").strip().lower()))
    monkeypatch.setattr(router, "default_pack", lambda: packs["tiga"])
    import kiro_byo.config as cfg
    monkeypatch.setattr(cfg, "default_pack", lambda: packs["tiga"], raising=False)


def _model(pid, pname, mid, name, *, tiers=(), tool_use=None, image=False,
           reasoning=None, ctx=None, effort=(), q=None, s=None, e=None,
           source="unknown", confidence="unknown"):
    """A model as a REAL user declares it; q/s/e default to None (unfilled)."""
    return ModelSpec(
        provider_id=pid, provider_name=pname, model_id=mid, name=name,
        context_window=ctx, max_output_tokens=8192 if ctx else None,
        input_modalities=(("text", "image") if image else ()),
        output_modalities=("text",),
        reasoning_supported=reasoning,
        effort_supported_levels=tuple(effort),
        tool_use=tool_use, transport="openai-compatible",
        routing_quality=q, routing_speed=s, routing_economy=e,
        routing_source=source, routing_confidence=confidence,
        routing_tiers=tuple(tiers),
        task_types=("unknown",), agent_candidate=True,
        active_profile=(("api_mode", "chat"),),
    )


def _provider(pid, name, models, default_model=""):
    return ProviderSpec(id=pid, name=name, type="openai-compatible",
                        base_url=f"https://{pid}.no-api.invalid/v1", api_key="x",
                        models=tuple(models), preset_id="custom", default_model=default_model)


def _config(providers, default_model=""):
    return KiroByoConfig(providers=tuple(providers), default_model=default_model,
                         exploration_enabled=False)


def _route(config, *, pack, policy, prompt, has_image=False, tools_required=False,
           tools_available=False):
    return route_model(config, pack=pack, policy=policy, prompt=prompt, history=[],
                       has_image=has_image, tools_required=tools_required,
                       tools_available=tools_available, use_runtime_evidence=False)


def _capability_pool():
    """No q/s/e anywhere, but the drawers DECLARE real differences."""
    return _config([
        _provider("p1", "供应商1", [
            _model("p1", "供应商1", "m-fast", "Fast", tiers=("fast",)),
            _model("p1", "供应商1", "m-reason", "Reason", reasoning=True, tool_use=True),
        ]),
        _provider("p2", "供应商2", [
            _model("p2", "供应商2", "m-vision", "Vision", image=True, tool_use=True),
            _model("p2", "供应商2", "m-strong", "Strong", tiers=("strong",),
                   reasoning=True, tool_use=True),
        ]),
    ])


# --- 1. declared differences -> the form x task matrix does not collapse -----
_TASKS = {
    "chat": dict(prompt="你好呀，今天过得怎么样？"),
    "code": dict(prompt="重构这个模块，修复并发 bug 并补测试。\n```python\ndef f(): pass\n```" * 20,
                 tools_required=True, tools_available=True),
    "vision": dict(prompt="看这张接线图，找出接错的地方。", has_image=True),
    "research": dict(prompt="对整个仓库做一次全面审计，交叉验证冲突说法。" * 8,
                     tools_required=True, tools_available=True),
}


def test_declared_difference_pool_does_not_collapse():
    config = _capability_pool()
    chosen = set()
    for pack, policy in FORMS:
        for task in _TASKS.values():
            d = _route(config, pack=pack, policy=policy, **task)
            assert d is not None
            chosen.add(f"{d.provider.id}/{d.model.model_id}")
    assert len(chosen) >= 2, f"七形态x多任务在有能力差异的池里塌缩成了单一模型: {chosen}"


# --- 2. image task lands on an image-declared model --------------------------
def test_image_task_prefers_declared_image_model():
    config = _capability_pool()
    d = _route(config, pack="tiga", policy="multi",
               prompt="看这张接线图，找出接错的地方。", has_image=True)
    assert d is not None
    assert "image" in {m.lower() for m in d.model.input_modalities}, \
        f"看图任务未落到声明 image 模态的模型: {d.provider.id}/{d.model.model_id}"


# --- 3. hand-filled score overrides derived prior ----------------------------
def test_hand_filled_quality_overrides_derived_prior():
    # A bare model that would get the strongest DERIVED prior (declared strong),
    # vs a plain model the user HAND-FILLED with top quality. Hand-fill must win
    # in a quality-leaning form.
    derived_strong = _model("p1", "供应商1", "m-derived-strong", "DerivedStrong",
                             tiers=("strong",), reasoning=True, tool_use=True)
    hand_top = _model("p2", "供应商2", "m-hand-top", "HandTop", tool_use=True,
                      q=0.99, s=0.5, e=0.5, source="catalogue", confidence="high")
    config = _config([_provider("p1", "供应商1", [derived_strong]),
                      _provider("p2", "供应商2", [hand_top])])
    d = _route(config, pack="tiga", policy="power",
               prompt="请做一次高质量的深度分析与重构。", tools_required=True, tools_available=True)
    assert d is not None
    assert d.model.model_id == "m-hand-top", \
        f"手填 quality=0.99 未压过推导先验，选了 {d.model.model_id}"
    # And the derived prior itself must stay bounded around the 0.58 base.
    dq, ds, de, _ = _derived_priors(derived_strong)
    assert 0.58 < dq <= 0.58 + 0.12 + 1e-9
    # A hand-filled field is returned by _model_priors, not the derived default.
    mq, _ms, _me, _reasons = _model_priors(hand_top)
    assert mq > dq


# --- 4. capability-identical text pool is stable and deterministic -----------
def test_identical_pool_is_stable_not_crash():
    plain = [
        _model("x", "厂商X", "model-a1", "A1"),
        _model("x", "厂商X", "model-a2", "A2"),
        _model("x", "厂商X", "model-a3", "A3"),
    ]
    config = _config([_provider("x", "厂商X", plain)])
    picks = []
    for _ in range(3):
        d = _route(config, pack="tiga", policy="multi", prompt="你好呀，今天怎么样？")
        assert d is not None
        picks.append(f"{d.provider.id}/{d.model.model_id}")
    # Deterministic: same input, same winner every time (no crash, no randomness).
    assert len(set(picks)) == 1, f"完全无差异的池子结果不稳定: {picks}"


# --- 5. code/agent task prefers tool_use + reasoning -------------------------
def test_code_task_prefers_tool_and_reasoning():
    config = _config([_provider("p", "供应商", [
        _model("p", "供应商", "plain", "Plain"),
        _model("p", "供应商", "coder", "Coder", tool_use=True, reasoning=True),
    ])])
    d = _route(config, pack="tiga", policy="power",
               prompt="重构这个模块，修复并发 bug 并补测试。\n```python\ndef f(): pass\n```" * 20,
               tools_required=True, tools_available=True)
    assert d is not None
    assert d.model.model_id == "coder", \
        f"代码任务未偏向 tool_use+reasoning 模型，选了 {d.model.model_id}"


# --- 6. routing makes ZERO real model/API calls ------------------------------
def test_routing_makes_no_network_call(monkeypatch):
    """Poison the network. If routing tried to 'try each provider' to pick a
    model, this would raise; it must not, because selection is pure local."""
    def _boom(*_a, **_k):
        raise AssertionError("routing/scoring must not open any network connection")

    monkeypatch.setattr(secure_http, "open_request", _boom)
    monkeypatch.setattr(urllib.request, "build_opener", _boom)

    config = _capability_pool()
    for pack, policy in FORMS:
        d = _route(config, pack=pack, policy=policy, prompt="请分析并给出方案。",
                   tools_required=True, tools_available=True)
        assert d is not None
    # _derived_priors in isolation is also pure arithmetic over declared fields.
    for p in config.providers:
        for m in p.models:
            assert _derived_priors(m)  # returns a tuple, raises nothing
