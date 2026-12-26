"""What a Bot's reply thread tells the user about its read-only boundary."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import chat_threads


@pytest.mark.parametrize(
    "boundary",
    [
        chat_threads.THREAD_BOUNDARY_PROMPT,
        chat_threads.THREAD_BOUNDARY_PROMPT_NO_SHELL,
        chat_threads.THREAD_BOUNDARY_PROMPT_LISTING,
        chat_threads.THREAD_BOUNDARY_PROMPT_FILE_READS,
        chat_threads.THREAD_BOUNDARY_PROMPT_FILE_READS_AND_SEARCH,
    ],
    ids=["shell", "no_shell", "listing", "file_reads", "file_reads_and_search"],
)
def test_every_read_only_boundary_says_why_changes_go_to_the_main_chat(boundary: str) -> None:
    # A bare "ask in the main chat" reads to the user as a setting left off.
    assert "no approval prompt" in boundary
    assert "no setting turns that on" in boundary


def test_read_only_fallback_says_why_changes_go_to_the_main_chat() -> None:
    assert "no approval prompt" in chat_threads._NO_TEXT_FALLBACK_TOOLS


def test_no_tools_boundary_names_the_backend_not_the_approval_prompt() -> None:
    # With no tools at all, lookups fail too: the approval prompt is not the cause.
    assert "no approval prompt" not in chat_threads.THREAD_BOUNDARY_PROMPT_NO_TOOLS
