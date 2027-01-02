"""A big repair backlog drains at a higher duty only while the host is idle."""

import threading
from types import SimpleNamespace

import pytest
from member_memory_helpers import env as _member_env

from kiro_crew import embeddings
from kiro_crew.slack import gateway as gateway_module
from kiro_crew.slack.gateway import BACKLOG_LOAD_COOLDOWN_SECS, GatewayOrchestrator
from kiro_crew.vector_memory_runtime import embedding_repair

env = _member_env


@pytest.fixture
def duty_config(monkeypatch):
    config = {}
    monkeypatch.setattr(embeddings, "_read_memory_config", lambda: config)
    return config


def test_boost_raises_only_the_shipped_duty_and_only_while_allowed(duty_config):
    idle = [True]
    assert embeddings.bulk_duty_cycle() == 0.2
    with embeddings.bulk_backlog_boost(lambda: idle[0]):
        assert embeddings.bulk_duty_cycle() == 0.5
        idle[0] = False
        assert embeddings.bulk_duty_cycle() == 0.2
        idle[0] = True
        duty_config["embedding_bulk_duty"] = 0.3
        assert embeddings.bulk_duty_cycle() == 0.3
        duty_config["embedding_bulk_duty"] = 0.2
        assert embeddings.bulk_duty_cycle() == 0.5
    assert embeddings.bulk_duty_cycle() == 0.2


def test_a_failing_idle_probe_keeps_the_default(duty_config):
    def probe():
        raise OSError("no load average here")

    with embeddings.bulk_backlog_boost(probe):
        assert embeddings.bulk_duty_cycle() == 0.2


def test_pending_rows_at_least_counts_both_kinds(env):
    tier = env.tiers["member-alice"]
    assert not embedding_repair.pending_rows_at_least(tier, 1)
    tier.set_semantic_if_absent("project.a", "x", 1.0, "user_explicit")
    tier.write_episodic("An episode written with no vector yet.", defer_embedding=True)
    assert embedding_repair.pending_rows_at_least(tier, 2)
    assert not embedding_repair.pending_rows_at_least(tier, 3)


def _visit(monkeypatch, *, backlog, load, turn):
    store = SimpleNamespace(embed_fn=lambda text: None, has_pending_embeddings=lambda: True)
    seen = []
    store.backfill_missing_embeddings = lambda **kw: seen.append(embeddings.bulk_duty_cycle())
    monkeypatch.setattr("kiro_crew.memory_stores.require_memory_store", lambda name: name)
    monkeypatch.setattr(
        "kiro_crew.memory_provider.resolver.builtin_background_allowed", lambda name: True
    )
    monkeypatch.setattr("kiro_crew.slack.gateway.peek_ready_shared_embedder", lambda: object())
    monkeypatch.setattr("kiro_crew.slack.gateway.reconcile_store_embedding_space", lambda s: 0)
    monkeypatch.setattr("kiro_crew.slack.gateway.store_embedding_space_is_stale", lambda s: False)
    monkeypatch.setattr(embedding_repair, "pending_rows_at_least", lambda s, n: backlog >= n)
    monkeypatch.setattr("os.getloadavg", lambda: (load, load, load), raising=False)
    monkeypatch.setattr("os.cpu_count", lambda: 4)
    monkeypatch.setattr("kiro_crew.memory_dream.person_turn_running", lambda gateway: turn)
    gateway = object.__new__(GatewayOrchestrator)
    gateway._auto_migrate_task = None
    gateway._memory_repair_stop = threading.Event()
    assert gateway._repair_store_once("member-alice", store, fresh=False)
    return seen


def _host(monkeypatch, *, load=1.0, turn=False, tight=False, cap_low=False):
    """A 4-core host: *load* runnable tasks, a chat turn or not, memory tight or ample.

    *cap_low*: the gateway's own cgroup cap is low while agent memory is ample.
    """
    host = SimpleNamespace(load=load, turn=turn, tight=tight, cap_low=cap_low)
    monkeypatch.setattr("os.getloadavg", lambda: (host.load,) * 3, raising=False)
    monkeypatch.setattr("os.cpu_count", lambda: 4)
    monkeypatch.setattr("kiro_crew.memory_dream.person_turn_running", lambda gateway: host.turn)
    monkeypatch.setattr(
        "kiro_crew.resource_status.probe",
        lambda cfg=None: SimpleNamespace(
            decision_posture="tight" if host.tight else "ample",
            under_pressure=host.tight,
            memory_pressure_held=False,
            gateway_cap_low=host.cap_low,
        ),
    )
    return host


class _SharedModel:
    """The shared backend: loaded by a cold wait, unloaded by evict_if_idle."""

    def __init__(self):
        self.loaded = False
        self.loads = 0
        self.evicts = []

    def wait(self, timeout, should_stop=None):
        self.loads += 1
        self.loaded = True
        return True

    def evict_if_idle(self, secs):
        self.evicts.append(secs)
        self.loaded = False
        return True


def _real_visit(monkeypatch, model):
    monkeypatch.setattr("kiro_crew.memory_stores.require_memory_store", lambda name: name)
    monkeypatch.setattr(
        "kiro_crew.memory_provider.resolver.builtin_background_allowed", lambda name: True
    )
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.peek_ready_shared_embedder",
        lambda: model if model.loaded else None,
    )
    monkeypatch.setattr(embeddings, "wait_for_cold_shared_embedder", model.wait)
    monkeypatch.setattr("kiro_crew.slack.gateway.reconcile_store_embedding_space", lambda s: 0)
    monkeypatch.setattr("kiro_crew.slack.gateway.store_embedding_space_is_stale", lambda s: False)
    gateway = object.__new__(GatewayOrchestrator)
    gateway._auto_migrate_task = None
    gateway._memory_repair_stop = threading.Event()
    return gateway


def _missing(tier):
    return tier.embedding_repair_state("")[1]


def test_an_idle_host_loads_a_cold_model_for_the_backlog_and_hands_it_back(env, monkeypatch):
    tier = env.tiers["member-alice"]
    for index in range(3):
        tier.set_semantic_if_absent(f"project.backlog{index}", "old", 1.0, "user_explicit")
    tier.embed_fn = lambda text: [1.0] + [0.0] * (tier._embedding_dim - 1)
    host = _host(monkeypatch)
    model = _SharedModel()
    gateway = _real_visit(monkeypatch, model)

    assert gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 1 and _missing(tier) == 0
    # Nothing left: the model the backlog loaded is offered back at once.
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.evicts == [60.0] and not model.loaded

    tier.set_semantic_if_absent("project.backlog9", "new", 1.0, "user_explicit")
    host.turn = True
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    host.turn, host.tight = False, True
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    host.tight, host.load = False, 2.0  # half a runnable task per core is busy
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 1 and _missing(tier) == 1


def test_rows_that_never_embed_cost_one_load_per_cooldown(env, monkeypatch, manual_clock):
    manual_clock.install(monkeypatch, gateway_module)
    tier = env.tiers["member-alice"]
    for index in range(2):
        tier.set_semantic_if_absent(f"project.stuck{index}", "old", 1.0, "user_explicit")
    tier.embed_fn = lambda text: None
    _host(monkeypatch)
    model = _SharedModel()
    gateway = _real_visit(monkeypatch, model)

    assert gateway._repair_store_once("member-alice", tier, fresh=False)
    model.loaded = False  # idle eviction
    manual_clock.advance(BACKLOG_LOAD_COOLDOWN_SECS - 1)
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 1 and _missing(tier) == 2
    # No progress is needed to retry after the cooldown.
    manual_clock.advance(1)
    assert gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 2 and _missing(tier) == 2
    model.loaded = False
    # Progress does not bypass the new cooldown.
    tier.delete_semantic("project.stuck0", "user_explicit")
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 2
    # Each store has its own allowance.
    bob = env.tiers["member-bob"]
    bob.set_semantic_if_absent("project.other", "old", 1.0, "user_explicit")
    bob.embed_fn = lambda text: None
    assert gateway._repair_store_once("member-bob", bob, fresh=False)
    assert model.loads == 3


def test_a_drained_store_loads_again_after_the_cooldown(env, monkeypatch, manual_clock):
    manual_clock.install(monkeypatch, gateway_module)
    tier = env.tiers["member-alice"]
    tier.set_semantic_if_absent("project.first", "old", 1.0, "user_explicit")
    tier.embed_fn = lambda text: [1.0] + [0.0] * (tier._embedding_dim - 1)
    _host(monkeypatch)
    model = _SharedModel()
    gateway = _real_visit(monkeypatch, model)

    assert gateway._repair_store_once("member-alice", tier, fresh=False)
    assert _missing(tier) == 0
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert not model.loaded
    # A seeded row queues no fresh visit; draining does not reset the cooldown.
    tier.set_semantic_if_absent("project.later", "new", 1.0, "user_explicit")
    manual_clock.advance(BACKLOG_LOAD_COOLDOWN_SECS - 1)
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 1 and _missing(tier) == 1
    manual_clock.advance(1)
    assert gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 2 and _missing(tier) == 0


@pytest.mark.parametrize("busy", ["turn", "tight", "load"])
def test_an_interrupted_load_retries_only_after_the_cooldown(env, monkeypatch, manual_clock, busy):
    manual_clock.install(monkeypatch, gateway_module)
    tier = env.tiers["member-alice"]
    tier.set_semantic_if_absent("project.waiting", "old", 1.0, "user_explicit")
    tier.embed_fn = lambda text: [1.0] + [0.0] * (tier._embedding_dim - 1)
    host = _host(monkeypatch)
    model = _SharedModel()
    gateway = _real_visit(monkeypatch, model)

    def load_then_busy(timeout, should_stop):
        manual_clock.advance(120)
        setattr(host, busy, 2.0 if busy == "load" else True)
        return model.wait(timeout, should_stop)

    monkeypatch.setattr(embeddings, "wait_for_cold_shared_embedder", load_then_busy)
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 1 and model.evicts == [60.0] and not model.loaded
    assert _missing(tier) == 1  # interrupted before any row could embed
    monkeypatch.setattr(embeddings, "wait_for_cold_shared_embedder", model.wait)
    host.turn, host.tight, host.load = False, False, 1.0
    # The cooldown starts when ready, not when the cold load began.
    manual_clock.advance(BACKLOG_LOAD_COOLDOWN_SECS - 1)
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 1 and _missing(tier) == 1
    manual_clock.advance(1)
    assert gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 2 and _missing(tier) == 0


def test_an_empty_store_keeps_a_model_another_backlog_loaded(env, monkeypatch):
    alice, bob, default = env.tiers["member-alice"], env.tiers["member-bob"], env.tiers[""]
    for index in range(40):
        alice.set_semantic_if_absent(f"project.backlog{index:02}", "old", 1.0, "user_explicit")
    alice.embed_fn = lambda text: [1.0] + [0.0] * (alice._embedding_dim - 1)
    _host(monkeypatch)
    model = _SharedModel()
    gateway = _real_visit(monkeypatch, model)

    assert gateway._repair_store_once("member-alice", alice, fresh=False)
    assert not gateway._repair_store_once("member-bob", bob, fresh=False)
    assert not gateway._repair_store_once("default", default, fresh=False)
    assert model.evicts == [] and model.loaded
    assert gateway._repair_store_once("member-alice", alice, fresh=False)
    assert model.loads == 1 and _missing(alice) == 8


def test_a_backlog_loaded_model_is_handed_back_when_a_turn_starts(env, monkeypatch, manual_clock):
    manual_clock.install(monkeypatch, gateway_module)
    tier = env.tiers["member-alice"]
    for index in range(40):
        tier.set_semantic_if_absent(f"project.backlog{index:02}", "old", 1.0, "user_explicit")
    host = _host(monkeypatch)
    model = _SharedModel()
    gateway = _real_visit(monkeypatch, model)
    embedded = []

    def embed(text):
        embedded.append(text)
        host.turn = len(embedded) == 3  # a person starts a turn mid-page
        return [1.0] + [0.0] * (tier._embedding_dim - 1)

    tier.embed_fn = embed
    assert gateway._repair_store_once("member-alice", tier, fresh=False)
    # The row whose embed saw the turn start is not committed; it stays pending.
    assert len(embedded) == 3 and _missing(tier) == 38
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.evicts == [60.0] and len(embedded) == 3
    host.turn = False
    manual_clock.advance(BACKLOG_LOAD_COOLDOWN_SECS - 1)
    assert not gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 1 and _missing(tier) == 38
    manual_clock.advance(1)
    assert gateway._repair_store_once("member-alice", tier, fresh=False)
    assert model.loads == 2 and _missing(tier) == 22


@pytest.mark.parametrize(
    ("fresh", "turn", "tight", "cap_low", "stops"),
    [
        (False, False, True, False, True),  # memory pressure stops the backlog
        (False, False, False, True, True),  # so does a low cap on the gateway's own cgroup
        (
            False,
            True,
            False,
            False,
            False,
        ),  # on a model loaded for others a turn preempts inference
        (True, True, True, False, False),  # queued fresh rows keep going
    ],
)
def test_which_sweeps_stop_between_rows(monkeypatch, fresh, turn, tight, cap_low, stops):
    _host(monkeypatch, turn=turn, tight=tight, cap_low=cap_low)
    store = SimpleNamespace(embed_fn=lambda text: None, has_pending_embeddings=lambda: True)
    seen = []
    store.backfill_missing_embeddings = lambda **kw: seen.append(kw["should_stop"]())
    model = _SharedModel()
    model.loaded = True
    gateway = _real_visit(monkeypatch, model)
    monkeypatch.setattr(embedding_repair, "pending_rows_at_least", lambda s, n: False)
    assert gateway._repair_store_once("member-alice", store, fresh=fresh)
    assert seen == [stops] and model.evicts == []


@pytest.mark.parametrize(
    ("backlog", "load", "turn", "duty"),
    [
        (500, 1.0, False, 0.5),  # big backlog, 0.25 load per core, no turn
        (499, 1.0, False, 0.2),  # backlog under the line
        (500, 2.0, False, 0.2),  # 0.5 load per core is busy
        (500, 1.0, True, 0.2),  # a chat turn is running
    ],
)
def test_visit_boosts_a_big_backlog_only_on_an_idle_host(
    duty_config, monkeypatch, backlog, load, turn, duty
):
    assert _visit(monkeypatch, backlog=backlog, load=load, turn=turn) == [duty]
    assert embeddings.bulk_duty_cycle() == 0.2
