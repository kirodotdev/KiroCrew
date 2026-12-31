"""A held Claude session's carried ``CLAUDE.md`` brings the files it ``@`` imports.

A session that leaves the ``project`` setting source out does not load the project's
memory files itself, so Crew's steering load carries them. Claude Code expands each
``@path`` import of those files; the carry brings the markdown files they import from
inside the project, and nothing from outside it.
"""

from __future__ import annotations

import json

import pytest


@pytest.mark.parametrize("only", [False, True])
def test_a_held_claude_session_gets_what_its_claude_md_imports(tmp_path, monkeypatch, only):
    from kiro_crew import context as ctx
    from kiro_crew.context_assembly.agent_spec import steering_resource_documents

    home = tmp_path / "home"
    home.mkdir()
    (home / "notes.md").write_text("HOME-BODY", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    repo = tmp_path / "repo"
    (repo / "~").mkdir(parents=True)
    (repo / "~" / "notes.md").write_text("Tilde folder rule.", encoding="utf-8")
    (repo / "guide").mkdir()
    (repo / "guide" / "rules.md").write_text("Answer in French.\n@more.md\n", encoding="utf-8")
    (repo / "guide" / "more.md").write_text("Use tabs.", encoding="utf-8")
    (repo / "guide" / "quoted.md").write_text("QUOTED-BODY", encoding="utf-8")
    (repo / "AGENTS.md").write_text("Agents rule.", encoding="utf-8")
    (tmp_path / "outside.md").write_text("OUTSIDE-BODY", encoding="utf-8")
    (repo / "CLAUDE.md").write_text(
        "@guide/rules.md\n@AGENTS.md\n@./~/notes.md\n@../outside.md\n`@guide/quoted.md`\n",
        encoding="utf-8",
    )
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "kirocrew.json").write_text(json.dumps({"name": "kirocrew"}), encoding="utf-8")
    monkeypatch.setattr(ctx, "kiro_agents_dir", lambda: agents)

    bodies = [
        body or ""
        for _p, _r, body in steering_resource_documents(
            str(repo), claude_memory=True, claude_memory_only=only
        )
    ]

    # The import and the file it imports in turn, each read once, but nothing from
    # outside the project and nothing named in a code span.
    assert any("Answer in French." in b for b in bodies) and "Use tabs." in bodies
    assert "Tilde folder rule." in bodies
    assert not any(word in b for b in bodies for word in ("OUTSIDE", "QUOTED", "HOME-BODY"))
    assert bodies.count("Agents rule.") == 1
