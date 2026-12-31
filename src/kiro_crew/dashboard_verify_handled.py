"""Script errors the page marks handled, which the page check must still count.

The Dashboard tab's init guard (``dashboard_frame._INIT_GUARD_JS``) counts every window
``error`` that a script raised and every ``unhandledrejection``, whether or not the page
called ``preventDefault()`` or returned ``true`` from ``window.onerror``, and withholds the
ready beacon for any of them. DevTools reports an error only when the page left it
unhandled, so a page that handles its own initial throw would pass the check and still be
kept off the tab.

:data:`REPORT_HANDLED_JS` runs before any page script, listens for the same events the
guard does, and in a task after each event (a microtask can run between two listeners of
one event, before the page's own has run), hands the ones the page marked handled to the
DevTools binding :data:`BINDING`. An error the page left unhandled is
already reported by the browser, so it is not reported again here.
"""

from __future__ import annotations

import json
from typing import Final, NamedTuple

#: The DevTools binding (``Runtime.addBinding``) a handled error is sent through.
BINDING: Final[str] = "__kirocrewHandledError"

#: Run before any page script. ``send``, ``defer`` and ``stringify`` are read before the
#: page can replace them, and the listeners are added as the tab's guard adds its own (the
#: ``error`` one in the capture phase, the ``unhandledrejection`` one not), so a page that
#: stops an event before the guard sees it stops it here too. Resource errors (``target``
#: is an element) are skipped, as the tab's guard skips them.
REPORT_HANDLED_JS: Final[str] = f"""
(function (send, defer, stringify) {{
  if (typeof send !== 'function' || typeof defer !== 'function') return;
  function after(event, fields) {{
    defer(function () {{
      if (!event.defaultPrevented) return;
      try {{ send(stringify(fields)); }} catch (err) {{}}
    }}, 0);
  }}
  addEventListener('error', function (event) {{
    if (event && event.target && event.target !== window) return;
    after(event, {{
      kind: 'exception', message: String(event.message || ''),
      line: event.lineno, column: event.colno, url: String(event.filename || '')
    }});
  }}, true);
  addEventListener('unhandledrejection', function (event) {{
    var message = '';
    try {{
      var reason = event.reason;
      message = reason instanceof Error ? reason.name + ': ' + reason.message : String(reason);
    }} catch (err) {{ message = 'a rejection value that cannot be shown'; }}
    after(event, {{ kind: 'rejection', message: message }});
  }});
}})(window[{BINDING!r}], window.setTimeout, JSON.stringify);
"""

#: The note a result carries when the page handled an error the check counted.
HANDLED_NOTE: Final[str] = (
    "The page's own error handler marked a script error handled. It still counts: the "
    "Dashboard tab keeps the previous page when the new one raises a script error before "
    "it has finished starting up."
)


class Handled(NamedTuple):
    kind: str
    message: str
    #: 0-based, as DevTools counts, or ``None``.
    line: int | None
    column: int | None
    url: str


def _zero_based(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value - 1
    return None


def parse(payload: object) -> Handled | None:
    """The error in a binding *payload* the page script sent, or ``None`` if it is not
    one. The page can call the binding itself, so every field is checked."""
    if not isinstance(payload, str):
        return None
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        # RecursionError: the page can call the binding with JSON nested past the limit.
        return None
    if not isinstance(data, dict):
        return None
    kind = "rejection" if data.get("kind") == "rejection" else "exception"
    message = str(data.get("message") or "")
    # The event's message carries the console's "Uncaught " prefix; DevTools' own
    # description of the same throw does not.
    message = message.removeprefix("Uncaught ") or "Uncaught"
    return Handled(
        kind,
        message,
        _zero_based(data.get("line")),
        _zero_based(data.get("column")),
        str(data.get("url") or ""),
    )
