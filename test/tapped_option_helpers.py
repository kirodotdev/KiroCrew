"""Shared pieces for the tests that a tapped chat option reaches the agent as written.

``quick_prompt_cr`` opts a saved prompt in as the ``/cr`` quick prompt, in a private
prompts folder, and ``recording_builder`` is a real ``ContextBuilder`` that keeps
every prompt it builds, so a test reads the exact text a turn sends. A module that
uses the fixture imports it by name.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import quick_prompts
from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

#: What a tapped option says: a leading token naming the ``/cr`` quick prompt.
LABEL = "/cr the retry path"
#: A marker only the ``/cr`` prompt's body carries.
BODY = "QUICKPROMPT-BODY"

_REQUEST = "[CURRENT USER REQUEST -- respond to this]"


@pytest.fixture
def quick_prompt_cr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``/cr`` opted in as a quick prompt whose body carries :data:`BODY`."""
    folder = tmp_path / "quick-prompts"
    folder.mkdir()
    (folder / "cr.md").write_text(
        f"---\nslash_command: true\n---\n{BODY}: review {{arg}} carefully.\n", encoding="utf-8"
    )
    monkeypatch.setattr(quick_prompts, "_user_prompts_dir", lambda: folder)
    return folder


class RecordingBuilder(ContextBuilder):
    """A real ``ContextBuilder`` that keeps every prompt ``build_message`` returns."""

    def __init__(self, root: Path) -> None:
        super().__init__(
            memory=MemoryStore(workspace=root / "ws"),
            skills=SkillsLoader(skills_path=root / "skills", install_builtins=False),
        )
        self.built: list[str] = []

    def build_message(self, text, *args, **kwargs):  # type: ignore[no-untyped-def]
        message, hook_result = super().build_message(text, *args, **kwargs)
        self.built.append(message)
        return message, hook_result

    def requests(self) -> list[str]:
        """The person's slice of each built prompt, after the request boundary."""
        return [m.split(_REQUEST)[-1].strip() for m in self.built]


def recording_builder(root: Path) -> RecordingBuilder:
    return RecordingBuilder(root)
