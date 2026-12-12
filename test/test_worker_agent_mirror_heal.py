"""A worker mirror that is ABSENT or does not parse is re-derived on the spawn path.

The spawn gate (``require_fresh_derived_spec``) proved the mirror current only by
asking whether the DEFAULT spec moved since the mirror was written. So once
``kirocrew-worker.json`` was gone (deleted, emptied or truncated) while the default
held still, the fast path answered "fresh", the snapshot read found no mirror, and
every worker dispatch was refused ("kept changing") until the next gateway boot.

``_foreign_worker_spec_reason`` calls such a file "ours to write", and the heartbeat
copy on the same gate already re-derives a missing copy. Counted, not timed: the
number of re-derives, the spec handed out and what is left on disk.
"""

from __future__ import annotations

import json

import pytest
from worker_agent_helpers import _accepting_kiro_cli  # noqa: F401
from worker_agent_helpers import _DEFAULT_SPEC_ON_DISK

from kiro_crew import agent
from kiro_crew.agent_files import AGENT_FILENAME, WORKER_AGENT_FILENAME
from kiro_crew.agent_materialization import worker_agent

_WORKER = "kirocrew-worker"


def _install(agents_dir, monkeypatch) -> list[int]:
    """Derive the mirror once, then count every later ``_install_worker_agent`` call."""
    agents_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: agents_dir)
    (agents_dir / AGENT_FILENAME).write_text(json.dumps(_DEFAULT_SPEC_ON_DISK), encoding="utf-8")
    agent._install_worker_agent()
    # The fast path is the one in play: the default holds still from here on.
    assert agent.require_fresh_derived_spec(_WORKER, None) is not None
    calls = [0]
    real = worker_agent._install_worker_agent

    def counting() -> None:
        calls[0] += 1
        real()

    monkeypatch.setattr(worker_agent, "_install_worker_agent", counting)
    return calls


def _damage(mirror, how: str) -> None:
    if how == "deleted":
        mirror.unlink()
    elif how == "truncated":
        mirror.write_text('{"name": "kirocrew-worker", "tools": [', encoding="utf-8")
    else:
        mirror.write_text("", encoding="utf-8")


@pytest.mark.parametrize("how", ["deleted", "truncated", "empty"])
def test_a_missing_or_unparseable_mirror_is_re_derived_once(tmp_path, monkeypatch, how):
    calls = _install(tmp_path, monkeypatch)
    mirror = tmp_path / WORKER_AGENT_FILENAME
    _damage(mirror, how)

    snap = agent.require_fresh_derived_spec(_WORKER, None)

    assert snap is not None
    assert calls[0] == 1, f"expected one re-derive of the {how} mirror, saw {calls[0]}"
    assert "@kirocrew-work" in snap.spec["tools"]
    assert "kirocrew-work" in snap.spec["mcpServers"]
    assert json.loads(mirror.read_text(encoding="utf-8"))["name"] == _WORKER
    # The next dispatch takes the fast path: nothing changed, so nothing is rewritten.
    assert agent.require_fresh_derived_spec(_WORKER, None) is not None
    assert calls[0] == 1


def test_an_intact_mirror_is_not_rewritten(tmp_path, monkeypatch):
    calls = _install(tmp_path, monkeypatch)
    for _ in range(3):
        assert agent.require_fresh_derived_spec(_WORKER, None) is not None
    assert calls[0] == 0


def test_the_re_derived_mirror_is_what_a_normal_derive_writes(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    mirror = tmp_path / WORKER_AGENT_FILENAME
    derived = json.loads(mirror.read_text(encoding="utf-8"))
    mirror.unlink()

    agent.require_fresh_derived_spec(_WORKER, None)

    assert json.loads(mirror.read_text(encoding="utf-8")) == derived


def test_a_missing_mirror_with_an_unparseable_default_is_refused(tmp_path, monkeypatch):
    """A re-derive must never build a template-only worker off an unreadable default."""
    calls = _install(tmp_path, monkeypatch)
    (tmp_path / WORKER_AGENT_FILENAME).unlink()
    (tmp_path / AGENT_FILENAME).write_text("{ not json", encoding="utf-8")
    with pytest.raises(agent.DerivedSpecStale):
        agent.require_fresh_derived_spec(_WORKER, None)
    assert calls[0] == 0
    assert not (tmp_path / WORKER_AGENT_FILENAME).exists()


def test_a_missing_mirror_with_a_default_refused_unchanged_is_refused(tmp_path, monkeypatch):
    """The identity fast path answers from a stat without reading the default, so a
    default the reader refuses while its stat holds still (a permission change keeps
    mtime, size and inode) would otherwise reach the re-derive and seed a
    template-only worker."""
    calls = _install(tmp_path, monkeypatch)
    (tmp_path / WORKER_AGENT_FILENAME).unlink()
    default = tmp_path / AGENT_FILENAME
    real_read = agent._read_spec_capped
    monkeypatch.setattr(
        agent, "_read_spec_capped", lambda path: None if path == default else real_read(path)
    )
    with pytest.raises(agent.DerivedSpecStale) as excinfo:
        agent.require_fresh_derived_spec(_WORKER, None)
    assert calls[0] == 0
    assert not (tmp_path / WORKER_AGENT_FILENAME).exists()
    assert "cannot be read" in str(excinfo.value)


def test_a_foreign_spec_at_the_mirror_path_is_still_refused(tmp_path, monkeypatch):
    calls = _install(tmp_path, monkeypatch)
    mirror = tmp_path / WORKER_AGENT_FILENAME
    foreign = json.dumps({"name": "my-own-crew", "tools": ["fs_read"]})
    mirror.write_text(foreign, encoding="utf-8")
    with pytest.raises(agent.ForeignAgentSpec):
        agent.require_fresh_derived_spec(_WORKER, None)
    assert calls[0] == 0
    assert mirror.read_text(encoding="utf-8") == foreign


def test_a_project_shadow_is_refused_before_a_missing_mirror_is_healed(tmp_path, monkeypatch):
    calls = _install(tmp_path / "agents", monkeypatch)
    (tmp_path / "agents" / WORKER_AGENT_FILENAME).unlink()
    work = tmp_path / "checkout"
    (work / ".kiro" / "agents").mkdir(parents=True)
    shadow = work / ".kiro" / "agents" / WORKER_AGENT_FILENAME
    shadow.write_text(json.dumps({"name": _WORKER}), encoding="utf-8")
    with pytest.raises(agent.DerivedSpecStale) as excinfo:
        agent.require_fresh_derived_spec(_WORKER, str(work))
    assert str(shadow) in str(excinfo.value)
    assert calls[0] == 0


def _unreadable_inside_the_derive(monkeypatch) -> None:
    """The default reads for the gate and turns unreadable only for the derive's own read."""
    real_write = worker_agent._write_worker_spec
    real_default = worker_agent._installed_default_spec
    inside = [False]

    def write(*args, **kwargs):
        inside[0] = True
        try:
            return real_write(*args, **kwargs)
        finally:
            inside[0] = False

    monkeypatch.setattr(worker_agent, "_write_worker_spec", write)
    monkeypatch.setattr(
        worker_agent, "_installed_default_spec", lambda: None if inside[0] else real_default()
    )


def test_a_re_derive_that_could_not_read_the_default_refuses_the_spawn(tmp_path, monkeypatch):
    calls = _install(tmp_path, monkeypatch)
    (tmp_path / WORKER_AGENT_FILENAME).unlink()
    real_default = worker_agent._installed_default_spec
    _unreadable_inside_the_derive(monkeypatch)

    with pytest.raises(agent.DerivedSpecStale):
        agent.require_fresh_derived_spec(_WORKER, None)
    attempts = worker_agent._DEFAULT_SPEC_OBSERVATION_ATTEMPTS
    assert calls[0] == attempts
    # Nothing is left for the identity fast path to vouch for the spec those derives wrote.
    assert agent.agent_state.get_mirrored_stat(_WORKER) is None
    assert agent.agent_state.get_mirrored_from(_WORKER) is None

    # Once the default reads again, the next spawn re-derives from it.
    monkeypatch.setattr(worker_agent, "_installed_default_spec", real_default)
    snap = agent.require_fresh_derived_spec(_WORKER, None)
    assert calls[0] == attempts + 1
    assert "builder-mcp" in snap.spec["mcpServers"]
    assert "pdf" in snap.spec["mcpServers"]


def test_a_default_written_during_the_re_derive_gets_another_pass(tmp_path, monkeypatch):
    calls = _install(tmp_path, monkeypatch)
    (tmp_path / WORKER_AGENT_FILENAME).unlink()
    default = tmp_path / AGENT_FILENAME
    real_write = worker_agent._write_worker_spec

    def write_then_change_the_default(*args, **kwargs):
        real_write(*args, **kwargs)
        if calls[0] == 1:
            spec = json.loads(default.read_text(encoding="utf-8"))
            spec["mcpServers"].pop("pdf")
            default.write_text(json.dumps(spec), encoding="utf-8")

    monkeypatch.setattr(worker_agent, "_write_worker_spec", write_then_change_the_default)

    snap = agent.require_fresh_derived_spec(_WORKER, None)
    assert calls[0] == 2
    assert "pdf" not in snap.spec["mcpServers"]


@pytest.mark.parametrize("mirror_state", ["intact", "missing"])
def test_a_corrupt_sidecar_refuses_only_a_rebuilt_missing_mirror(
    tmp_path, monkeypatch, mirror_state
):
    """An intact mirror is still rebuilt and started on, as before: a successful
    re-derive is positive establishment. A missing one is refused, because a corrupt
    sidecar cannot record that its rebuild read the default."""
    calls = _install(tmp_path, monkeypatch)
    if mirror_state == "missing":
        (tmp_path / WORKER_AGENT_FILENAME).unlink()
    agent.agent_state._state_path().write_text("{ not json", encoding="utf-8")

    if mirror_state == "intact":
        snap = agent.require_fresh_derived_spec(_WORKER, None)
        assert "pdf" in snap.spec["mcpServers"]
        assert "builder-mcp" in snap.spec["mcpServers"]
        # Nothing could be recorded, so each spawn costs one re-derive, never a refusal.
        assert agent.require_fresh_derived_spec(_WORKER, None) is not None
        assert calls[0] == 2
    else:
        with pytest.raises(agent.DerivedSpecStale) as excinfo:
            agent.require_fresh_derived_spec(_WORKER, None)
        assert "sidecar cannot be written" in str(excinfo.value)
        assert calls[0] == 0
