"""Per-test reset of the chat search redaction memo (``kiro_crew.search_shown_text``).

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_sel_clean_text_memo():
    """Start each test with an empty SEL clean-string memo.

    ``sel_clean_text`` keys on the text alone, so a string one test's redaction
    pass found clean would skip a later test's patched pass over the same string.
    """

    def clear():
        module = sys.modules.get("kiro_crew.sel_clean_text")
        if module is not None:
            module._clean.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_clean_text_memory():
    """Start each test with no text known to hold no credential.

    ``security.clean_text_fabric`` keeps the texts a search found nothing in, and a rule a
    test patches is no part of what it keys on.
    """

    def clear():
        module = sys.modules.get("kiro_crew.security.clean_text_fabric")
        for half in ("_young", "_old"):
            # Not there yet while a thread the test left is importing the module.
            getattr(module, half, set()).clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_search_shown_text_memo():
    """Start each test with an empty redaction memo for chat search.

    ``search_shown_text`` keeps texts by digest with the form ``redact`` gave
    them, and its epoch does not cover a rule table a test patches. A form one
    test left could answer the next test's search under other redaction rules.
    """

    def clear():
        module = sys.modules.get("kiro_crew.search_shown_text")
        if module is not None:
            module._clean.clear()
            module._changed.clear()
            module._changed_chars = 0
            module._memo_epoch = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fresh_moving_picture_reads():
    """Forget which pictures the chat search found moving, before and after each test.

    ``dashboard.chat_history_search._moves_at`` is an ``lru_cache`` keyed on a
    picture's path, time and size, so one test's answer for a ``tmp_path`` file
    would be reused by a later test that writes the same path in the same tick.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.chat_history_search")
        if module is not None:
            module._moves_at.cache_clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_bedrock_kb_client_setups():
    """Start each test with no Bedrock KB client setup in flight.

    ``bedrock_kb._client_setups`` makes a search for a profile wait for, or
    fail open on, a setup of that profile still running, so a fake helper one
    test left blocked would turn the next test's search for it away.
    """

    def clear():
        module = sys.modules.get("kiro_crew.knowledge.connectors.bedrock_kb")
        if module is not None:
            with module._client_setups_lock:
                module._client_setups.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_chat_search_cache_stores():
    """Start each test with no chat history search cache store open.

    ``chat_search_cache`` keeps one store per sessions directory (``_stores``,
    emptied by ``reset_stores``) with its open
    SQLite connections and the transcript revision each chat was last brought to,
    and ``chat_history_cached`` keeps the builds in flight. A store one test left
    would hold a connection into that test's removed ``tmp_path``.
    """

    def clear():
        module = sys.modules.get("kiro_crew.chat_search_cache")
        if module is not None:
            module.reset_stores()
        glue = sys.modules.get("kiro_crew.dashboard.chat_history_cached")
        if glue is not None:
            glue._updates.clear()
            executor, glue._executor = glue._executor, None
            if executor is not None:
                # A build a test left running finishes before the next test.
                executor.shutdown(wait=True)

    clear()
    try:
        yield
    finally:
        clear()
