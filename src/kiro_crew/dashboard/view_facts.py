"""Notes the prepared views share: the config and who writes it, masks, and one file.

A view whose answer is made from the config (:mod:`kiro_crew.dashboard.prepared_view`) loads
it through :func:`noted_config`. **Why the notes prove the same config.** The loaded values
are a function of ``config.json`` and ``config.local.json``, and ``load_memo.config_signature``
is the stamp of both files with the count every writer of this process moves
(``_invalidate_config_cache``). The config loader's own cache rests on the same stamp, so an
answer kept under it is never older than a fresh ``KiroCrewConfig.load`` would be. Two loads
prove nothing, and their answer is used once: a loader a test put in place of
``KiroCrewConfig.load``, which may change its object in memory, and a load that could not
read a file whole and fell back to defaults.

The count alone is also noted (:func:`note_config_writes`): it is asked from memory, so after
a config write of this process a kept answer is dropped before any file is looked at.
Every load goes through ``load_memo.memoized``, so the answers made from one state of the
files hold one config object between them, not one each.

A view that shows masked text calls :func:`note_redaction` before its first mask. A mask is a
function of its text and of :func:`mask_rules`, all held in this process's memory.

:func:`note_file` is for a reader that refuses a link on its way to the file. The file's own
stamp proves what it holds, and the steps prove that none of them became a link.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.config.load_memo import _loader_is_original, config_signature, memoized
from kiro_crew.config.validation import _CONFIG_CACHE
from kiro_crew.dashboard.read_facts import ReadFacts
from kiro_crew.platform.context import current_context, last_redact_degrade
from kiro_crew.search_shown_text import redaction_epoch
from kiro_crew.security.exfil import _exempt_exact_hosts

if TYPE_CHECKING:
    from kiro_crew.config.loader_config import KiroCrewConfig


def note_config_writes(facts: ReadFacts) -> None:
    """A config write of this process ends *facts*. Asked from memory."""
    facts.live(_CONFIG_CACHE.generation, _CONFIG_CACHE.generation())


def noted_config(facts: ReadFacts, load: Callable[[], KiroCrewConfig]) -> KiroCrewConfig:
    """``load()``, the caller's own ``KiroCrewConfig.load``, with what it reads noted first.

    Reads the files' stamps and maybe the files: for a worker thread, like the load. Every
    caller gets one object while the files are unchanged, so it is for reading only.
    """
    if not _loader_is_original(load):
        facts.unprovable()
        return load()
    note_config_writes(facts)
    facts.value(config_signature, config_signature())
    config = memoized("prepared_view.config", load, lambda loaded: loaded)
    if getattr(config, "_content_digest", None) is None:
        facts.unprovable()
    return config


def mask_rules() -> tuple[object, ...]:
    """What a mask answers by besides its text: the rules, their switches, the edition's own.

    ``None`` stands for an edition that could not be composed. The masks then run the
    built-in rules, and the edition's appearance is a change. They run them too when the
    edition's own fail, so each such failure is a change.
    """
    edition: object = None
    with contextlib.suppress(Exception):
        edition = current_context().credentials
    return (*redaction_epoch(), _exempt_exact_hosts(), edition, last_redact_degrade())


def note_redaction(facts: ReadFacts) -> None:
    """A change of the redaction rules ends *facts*. Call it before the first mask."""
    facts.live(mask_rules, mask_rules())


def note_file(facts: ReadFacts, base: Path, *names: str) -> str:
    """Note the file *names* leads to below *base*, and each step to it. Returns its path."""
    path = os.path.join(base, *names)
    try:
        facts.stat(path)
    except (OSError, ValueError):
        pass  # noted: the file's appearance is a change
    folder = str(base)
    for name in names:
        step = os.path.join(folder, name)
        seen: os.stat_result | OSError | ValueError
        try:
            seen = os.lstat(step)
        except (OSError, ValueError) as exc:
            seen = exc
        facts.component(folder, step, seen)
        folder = step
    return path
