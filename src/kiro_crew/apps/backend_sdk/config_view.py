"""Read-only views of the operator's settings an app's output follows (seam level 26).

The dashboard's UI language, for an app whose model prompts ask for prose in the
language the person reads the dashboard in, and the gate that admits a language tag a
request hands over (the one the browser resolved when nothing is configured). Each is
the gateway's own reader, looked up when it runs: no copy of the shipped catalog list,
no second tag grammar. Nothing here writes the config or reads any other part of it.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def ui_language() -> str:
    """The dashboard's UI language as a shipped BCP-47 tag, or ``""`` when unknown.

    ``kiro_crew.context.ui_language_tag`` over ``KiroCrewConfig.load()``, the resolver
    the gateway's own session context and chat titles use: ``dashboard.language`` when
    it is tag-shaped and names a catalog the dashboard ships. ``""`` means the backend
    does not know (the "follow the browser" default, a malformed value, an unshipped
    language, or a config that cannot be read), never "English", so the caller adds no
    language instruction then. Blocking (it reads the config file): call it off the
    event loop.
    """
    from kiro_crew import context
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        tag = context.ui_language_tag(KiroCrewConfig.load())
    except Exception:  # noqa: BLE001 - an unreadable config is "not known", never a guess
        logger.debug("backend sdk: the UI language could not be read", exc_info=True)
        return ""
    return tag if isinstance(tag, str) else ""


def normalize_ui_language_tag(value: object) -> str:
    """*value* when it is a language tag the dashboard ships, else ``""``.

    ``kiro_crew.context.normalize_ui_language_tag``, the one gate both the configured
    language and a request's hint pass: a non-string, a blank, a value that is not
    tag-shaped and a tag naming no shipped catalog are ``""``. For a tag a request
    carries, so client text is never pasted into a prompt unchecked.
    """
    from kiro_crew import context

    return context.normalize_ui_language_tag(value, source="app language hint")


def is_model_picker_id(value: object) -> bool:
    """Whether *value* has the shape of a model id the dashboard's model picker accepts.

    ``kiro_crew.validation.MODEL_PICKER_HIDDEN_MODEL_ID_RE``, matched whole: the
    grammar the picker holds a catalog id to (an alphanumeric first character, then
    the punctuation provider ids carry, bounded length, no whitespace or control
    characters). A shape check only, for an app that stores a model a person picked
    from :meth:`AppContext.model_list`: whether the account can run the id is a
    question only a live session answers. ``False`` for a non-string.
    """
    from kiro_crew import validation

    return isinstance(value, str) and (
        validation.MODEL_PICKER_HIDDEN_MODEL_ID_RE.fullmatch(value) is not None
    )


__all__ = ["is_model_picker_id", "normalize_ui_language_tag", "ui_language"]
