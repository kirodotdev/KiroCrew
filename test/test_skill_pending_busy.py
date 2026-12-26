"""A pending candidate whose file another program holds open is busy, not unsafe."""

from __future__ import annotations

import errno
import json
import logging
from types import SimpleNamespace

import pytest

from conftest import make_escaping_link
from kiro_crew import skills as sk
from kiro_crew.dashboard.handlers import prompts as H
from kiro_crew.platform_compat_links import PinnedDirectory
from kiro_crew.skill_runtime import auto_skills
from kiro_crew.skills import (
    AutoSkillProvenance,
    PendingApprovalRefused,
    PendingDismissRefused,
    SkillsLoader,
)
from kiro_crew.skills_pending_busy import PendingCandidateBusy, is_busy_error

_SLUG = "held-cand"


def _sharing_violation() -> PermissionError:
    # What Windows raises for a file held open without read sharing. Linux has no
    # ``winerror``, so the attribute is set the way the Windows constructor sets it.
    exc = PermissionError(errno.EACCES, "The process cannot access the file")
    exc.winerror = 32  # type: ignore[attr-defined]
    return exc


@pytest.fixture()
def loader(tmp_path):
    ld = SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)
    ld.stage_skill_candidate(
        _SLUG,
        description="held candidate",
        triggers="held",
        procedure_md="## Steps\n1. go\n",
        provenance=AutoSkillProvenance(session_key="s", created_at=AutoSkillProvenance.now_iso()),
    )
    return ld


@pytest.fixture()
def hold(monkeypatch):
    """``hold["SKILL.md"] = exc`` makes the pinned read of that name raise *exc*."""
    held: dict[str, OSError] = {}
    original = PinnedDirectory.read_text

    def _read_text(self, name, *args, **kwargs):
        if name in held:
            raise held[name]
        return original(self, name, *args, **kwargs)

    monkeypatch.setattr(PinnedDirectory, "read_text", _read_text)
    return held


def _events(monkeypatch) -> list[dict]:
    events: list[dict] = []
    monkeypatch.setattr(
        H, "_sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: events.append(kw))
    )
    return events


def _detail_req(loader, slug=_SLUG):
    state = SimpleNamespace(context_builder=SimpleNamespace(skills=loader))
    return SimpleNamespace(app={"state": state}, match_info={"slug": slug})


def test_busy_classification_is_only_sharing_lock_and_ebusy():
    lock = PermissionError(errno.EACCES, "locked")
    lock.winerror = 33  # type: ignore[attr-defined]
    assert is_busy_error(_sharing_violation())
    assert is_busy_error(lock)
    assert is_busy_error(OSError(errno.EBUSY, "busy"))
    assert not is_busy_error(PermissionError(errno.EACCES, "denied"))
    assert not is_busy_error(OSError(errno.ELOOP, "link"))
    assert not is_busy_error(OSError("refusing a scanned tree over its entry limit"))
    assert not is_busy_error(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"))


def test_a_held_skill_md_raises_busy_and_reads_after_the_hold(loader, hold, caplog):
    pdir = loader._pending_root() / _SLUG
    assert loader._read_candidate_pinned(pdir) is not None
    hold["SKILL.md"] = _sharing_violation()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.skills"):
        for _ in range(2):
            with pytest.raises(PendingCandidateBusy):
                loader._read_candidate_pinned(pdir)
    lines = [r.getMessage() for r in caplog.records if "pending skill unreadable" in r.message]
    assert lines == ["pending skill unreadable; step=skill_md error=PermissionError"]
    del hold["SKILL.md"]
    body, _meta, _scripts = loader._read_candidate_pinned(pdir)
    assert "go" in body


def test_a_busy_meta_json_raises_busy(loader, hold):
    pdir = loader._pending_root() / _SLUG
    assert (pdir / ".meta.json").is_file()
    hold[".meta.json"] = OSError(errno.EBUSY, "busy")
    with pytest.raises(PendingCandidateBusy):
        loader._read_candidate_pinned(pdir)


def test_a_busy_candidate_directory_raises_busy(loader, monkeypatch):
    def _pin(_path):
        raise OSError(errno.EBUSY, "busy")

    monkeypatch.setattr(sk, "pinned_directory", _pin)
    with pytest.raises(PendingCandidateBusy):
        loader._read_candidate_pinned(loader._pending_root() / _SLUG)


def test_a_plain_permission_refusal_stays_a_refusal(loader, hold):
    hold["SKILL.md"] = PermissionError(errno.EACCES, "denied")
    assert loader._read_candidate_pinned(loader._pending_root() / _SLUG) is None


@pytest.mark.asyncio
async def test_detail_answers_retryable_503_while_held_and_200_after(loader, hold, monkeypatch):
    events = _events(monkeypatch)
    hold["SKILL.md"] = _sharing_violation()
    resp = await H.api_skill_pending_detail(_detail_req(loader))
    assert resp.status == 503
    assert resp.headers["Retry-After"] == "1"
    data = json.loads(resp.body.decode())
    assert data["code"] == "pending_skill_busy"
    assert "plain directory" not in data["error"]
    assert "try again" in data["error"]
    assert events[-1]["outcome"] == "error"
    assert events[-1]["metadata"] == {"slug": _SLUG, "reason": "busy"}

    del hold["SKILL.md"]
    resp = await H.api_skill_pending_detail(_detail_req(loader))
    assert resp.status == 200
    assert json.loads(resp.body.decode())["name"] == f"auto/{_SLUG}"


@pytest.mark.asyncio
async def test_detail_of_a_linked_candidate_keeps_the_structural_404(loader, monkeypatch, tmp_path):
    _events(monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("x", encoding="utf-8")
    make_escaping_link(loader._pending_root() / _SLUG, outside)
    resp = await H.api_skill_pending_detail(_detail_req(loader))
    assert resp.status == 404
    data = json.loads(resp.body.decode())
    assert data["code"] == "pending_skill_unreadable"
    assert data["error"] == (
        "this candidate is still pending, but its files are not a plain "
        "directory, so it cannot be read safely"
    )


def test_approve_and_dismiss_treat_a_held_file_as_an_unreadable_read(loader, hold):
    seen = loader.get_pending_skill(_SLUG)["content_sha256"]
    hold["SKILL.md"] = _sharing_violation()
    with pytest.raises(PendingApprovalRefused) as approve:
        loader.approve_pending_as_read(_SLUG, seen)
    assert approve.value.reason == "content_changed"
    with pytest.raises(PendingDismissRefused) as dismiss:
        loader.dismiss_pending_skill(_SLUG, seen)
    assert dismiss.value.reason == "content_changed"
    assert (loader._pending_root() / _SLUG).is_dir()


def test_update_replacement_skips_a_held_candidate(loader, hold):
    pdir = loader._pending_root() / _SLUG
    hold["SKILL.md"] = _sharing_violation()
    assert auto_skills._staged_digest(loader, pdir) is None
    assert auto_skills._replace_queued_updates(loader, loader._pending_root(), "t", "other") == []
    assert pdir.is_dir()
