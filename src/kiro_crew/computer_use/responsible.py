"""The app macOS holds responsible for computer use's grants: its wire vocabulary.

macOS attributes an Accessibility or Screen Recording grant to the process it holds
responsible for the one that asks, usually the app that started the process tree: the
desktop app, or the terminal a gateway was started from. The reading itself lives in
:func:`kiro_crew.computer_use.permissions.responsible_app`. This module holds only what
every surface shares, so the gateway's config route can check the probe child's answer
without importing the native layer:

* a closed set of kinds, sent as codes. The CLI renders English from them and the
  Settings page renders its own catalog line, so no English crosses HTTP;
* a display name, cleaned of control and format characters and capped. No path, bundle
  id or icon crosses HTTP.

``self`` is deliberately its own kind and names no holder. macOS answers "the process
itself" both for a process launchd started and for one whose starting app has quit, so
the reading cannot tell those apart; the remedy it leads to (start Kiro Crew from the
desktop app or a terminal kept open) is right in both cases. It names nothing: a live
parent there is a program, such as the Python that started the gateway, which nobody
can quit and reopen.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

#: macOS gave no answer: the lookup is missing on this macOS, the record could not be
#: read, or this is not a Mac.
KIND_UNKNOWN = "unknown"
#: macOS holds the process itself responsible (a background service, or the app that
#: started it quit). ``name`` is empty.
KIND_SELF = "self"
#: The app that started the gateway directly, with the gateway's program inside it: the
#: desktop app.
KIND_THIS_APP = "this_app"
#: A program that is not an app, named by its file name.
KIND_PROGRAM = "program"
#: An app that holds a process with a controlling terminal: a terminal, or an editor
#: with a terminal pane.
KIND_TERMINAL = "terminal"
#: Any other app.
KIND_OTHER_APP = "other_app"

RESPONSIBLE_KINDS: frozenset[str] = frozenset(
    {KIND_UNKNOWN, KIND_SELF, KIND_THIS_APP, KIND_PROGRAM, KIND_TERMINAL, KIND_OTHER_APP}
)

#: The longest display name sent. A bundle name is a short label; the cap bounds what a
#: renamed bundle can put on the Settings page.
MAX_NAME_CHARS = 64

#: Wire keys, so the probe child, the config route and the CLI share one spelling.
KEY_RESPONSIBLE = "responsible"
KEY_KIND = "kind"
KEY_NAME = "name"
#: Sent only when true, and never by the doctor.
KEY_APP_STARTED_GATEWAY = "app_started_gateway"


def clean_name(text: str) -> str:
    """*text* without control or format characters, trimmed and capped.

    A bundle's file name is chosen by whoever made it, so a bidirectional override or a
    newline in it must not reach the page or the terminal.
    """
    kept = "".join(char for char in text if not unicodedata.category(char).startswith("C"))
    return kept.strip()[:MAX_NAME_CHARS].strip()


@dataclass(frozen=True)
class ResponsibleApp:
    """One reading: a kind from :data:`RESPONSIBLE_KINDS` and a display name.

    ``app_started_gateway`` is true only on an ``other_app`` answer, where the desktop
    app the gateway's program lies in is the gateway's live parent. Quitting that app
    and opening it directly then changes the holder; in any other case, or when it is
    not known, it is false.
    """

    kind: str = KIND_UNKNOWN
    name: str = ""
    app_started_gateway: bool = False

    def as_dict(self) -> dict[str, str | bool]:
        out: dict[str, str | bool] = {KEY_KIND: self.kind, KEY_NAME: self.name}
        if self.app_started_gateway:
            out[KEY_APP_STARTED_GATEWAY] = True
        return out


def from_wire(raw: object) -> ResponsibleApp:
    """A reading parsed from the probe child's JSON. Never raises.

    Anything outside the closed kind set, or a name that is not a string, reads as
    ``unknown`` with no name: the child is a separate process, and the page must render
    whatever it printed.
    """
    if not isinstance(raw, dict):
        return ResponsibleApp()
    kind = raw.get(KEY_KIND)
    name = raw.get(KEY_NAME)
    if not isinstance(kind, str) or kind not in RESPONSIBLE_KINDS or not isinstance(name, str):
        return ResponsibleApp()
    return ResponsibleApp(
        kind=kind,
        name=clean_name(name),
        app_started_gateway=kind == KIND_OTHER_APP and raw.get(KEY_APP_STARTED_GATEWAY) is True,
    )


__all__ = [
    "KEY_APP_STARTED_GATEWAY",
    "KEY_KIND",
    "KEY_NAME",
    "KEY_RESPONSIBLE",
    "KIND_OTHER_APP",
    "KIND_PROGRAM",
    "KIND_SELF",
    "KIND_TERMINAL",
    "KIND_THIS_APP",
    "KIND_UNKNOWN",
    "MAX_NAME_CHARS",
    "RESPONSIBLE_KINDS",
    "ResponsibleApp",
    "clean_name",
    "from_wire",
]
