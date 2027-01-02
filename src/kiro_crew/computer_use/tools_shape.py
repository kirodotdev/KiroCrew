"""Response shaping for the computer-use tools: the ceiling, the redaction and the render.

Every model-facing body a tool returns that can quote the operator's desktop passes
through here: one flat sentence (:func:`_shape_desktop_sentence`), the application list
(:func:`_render_apps`) and a window's tree (:func:`_render_snapshot`, and
:func:`_shape_snapshot` for a caller that also needs the shaped snapshot). Each puts the data
through ``gate.apply_observation_ceiling`` and then the renderer's redaction pass, in that
order, so a channel the ceiling withholds never reaches a renderer.

:mod:`kiro_crew.computer_use.tools` is this module's import path and patch surface (a
:mod:`kiro_crew._facade_mirror` facade); nothing outside that family imports it.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any, Mapping, Sequence

from kiro_crew.computer_use import gate, policy, refresh_diff, render, service, structured
from kiro_crew.computer_use.types import (
    GOVERNED_VALUE_PLACEHOLDER,
    OBS_ELEMENT_VALUES,
    OBS_SUPPRESSED_BY_POLICY,
    OBS_SUPPRESSED_KEY,
    AppRef,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)

# Quoted runs inside a refusal sentence. EVERY place this package interpolates
# desktop-derived text into a refusal wraps it in quotes (``render.describe_record``
# uses ``"``, the drivers' app/action details use ``'``), so this is what
# :func:`_strip_desktop_detail` removes when the ``element_values`` channel is
# denied. Non-greedy, and both quote styles, so a sentence carrying two quoted
# fragments (a drift message names the old AND the new element) loses both.
_QUOTED_RUN_RE = re.compile(r"\"[^\"]*\"|'[^']*'")


def _shape_desktop_sentence(detail: str, *, session_key: str, agent: str, app: str) -> str:
    """Put one flat sentence quoting the desktop through the ceiling and redaction.

    The two controls :func:`_refusal` documents, without its audit or its prefix, so a
    sentence that is not a refusal (``REFRESH_UNAVAILABLE``'s reason) is shaped the
    same way.
    """
    if OBS_ELEMENT_VALUES not in gate.permitted_observation_channels(
        session_key=session_key, agent=agent, app=app
    ):
        # Before the path scrub, matching ``apply_observation_ceiling``'s own
        # ordering: a fragment already replaced by the placeholder needs no scrub.
        detail = _strip_desktop_detail(detail)
    shaped = gate.apply_observation_ceiling(
        {gate.PAYLOAD_TEXT: detail},
        session_key=session_key,
        agent=agent,
        app=app,
    )
    return policy.redact_result(str(shaped.get(gate.PAYLOAD_TEXT) or ""))


def _strip_desktop_detail(text: str) -> str:
    """Drop every quoted fragment from a refusal, keeping its instruction.

    Used only when the ``element_values`` channel is DENIED. Every place this
    package interpolates desktop text into a refusal wraps it in quotes
    (``render.describe_record`` uses ``"`` for a title, and the drivers plus
    ``policy`` use ``'`` for an app label), so replacing each quoted run with the
    governance placeholder removes the disclosure while leaving the actionable half
    intact: ``element_index 7 changed since the last computer_get_state (was
    <redacted:policy>, now <redacted:policy>). Call computer_get_state again.``

    A blunt instrument on purpose. A refusal is one flat sentence with no field
    structure for the ceiling to narrow, so it is biased toward OVER-redacting: a
    reason string carrying two apostrophes has its middle replaced too. That costs
    a little prose on a path the operator has already chosen to lock down, whereas
    under-redacting is the disclosure this function exists to prevent.
    """
    return _QUOTED_RUN_RE.sub(GOVERNED_VALUE_PLACEHOLDER, text)


def _render_apps(
    apps: Sequence[AppRef], *, session_key: str, agent: str, app: str, note: str = ""
) -> str:
    """Shape and render the application list through the observation ceiling.

    *note* is the driver's own sentence that the listing is incomplete, carried as
    one of the list's notes.
    """
    payload = {
        gate.PAYLOAD_APPS: tuple(
            {
                "name": ref.name,
                "bundle_id": ref.bundle_id,
                "pid": ref.pid,
                "other_space": ref.other_space,
                "off_screen": ref.off_screen,
                "named": ref.named,
                "more_away": ref.more_away,
                "windows_cut": ref.windows_cut,
                gate.APP_WINDOW_TITLE_KEY: ref.window_title,
            }
            for ref in apps
        ),
        gate.PAYLOAD_NOTES: (note,) if note else (),
    }
    shaped = gate.apply_observation_ceiling(payload, session_key=session_key, agent=agent, app=app)
    rebuilt = tuple(
        AppRef(
            name=str(entry.get("name") or ""),
            pid=int(entry.get("pid") or 0),
            bundle_id=str(entry.get("bundle_id") or ""),
            other_space=bool(entry.get("other_space")),
            off_screen=str(entry.get("off_screen") or ""),
            named=str(entry.get("named") or ""),
            more_away=int(entry.get("more_away") or 0),
            windows_cut=bool(entry.get("windows_cut")),
            window_title=str(entry.get(gate.APP_WINDOW_TITLE_KEY) or ""),
        )
        for entry in shaped.get(gate.PAYLOAD_APPS) or ()
        if isinstance(entry, Mapping)
    )
    return _with_notes(render.render_apps(rebuilt), shaped)


def _render_snapshot(
    snap: Snapshot,
    req: SnapshotRequest,
    *,
    session_key: str,
    agent: str,
    app: str,
    extra_notes: tuple[str, ...] = (),
    screenshot_suppressed: bool = False,
) -> str:
    """Shape and render one snapshot through the observation ceiling; the text only."""
    return _shape_snapshot(
        snap,
        req,
        session_key=session_key,
        agent=agent,
        app=app,
        extra_notes=extra_notes,
        screenshot_suppressed=screenshot_suppressed,
    )[0]


def _shape_snapshot(
    snap: Snapshot,
    req: SnapshotRequest,
    *,
    session_key: str,
    agent: str,
    app: str,
    extra_notes: tuple[str, ...] = (),
    screenshot_suppressed: bool = False,
) -> "tuple[str, Snapshot]":
    """Shape and render one snapshot through the observation ceiling.

    The snapshot is flattened into the structured payload the ceiling understands,
    narrowed, and then rebuilt, so the ceiling shapes the DATA rather than a
    request flag, and an implementation that attached a screenshot unconditionally
    still could not leak past a deny.

    Returns the rendered text and the rebuilt snapshot it was rendered from: the
    elements and screenshot the ceiling left, the window title it left in
    ``heading``, and no image bytes when it withheld the screenshot. Its texts are
    the cleaned ones (``render.cleaned``). It holds every record the ceiling left,
    also the ones a tree cut to the reply size does not show.
    """
    snap = render.cleaned(snap)
    assert snap.heading is not None
    name, bundle_id, title = snap.heading
    payload: dict[str, Any] = {
        gate.PAYLOAD_WINDOW_TITLE: title,
        gate.PAYLOAD_ELEMENTS: tuple(_element_payload(elem) for elem in snap.elements),
        gate.PAYLOAD_SCREENSHOT: snap.image_path,
        "screenshot_width": snap.image_width,
        "screenshot_height": snap.image_height,
        "screenshot_bytes": len(snap.image_jpeg),
        gate.PAYLOAD_NOTES: extra_notes,
    }
    if screenshot_suppressed:
        payload[OBS_SUPPRESSED_KEY] = OBS_SUPPRESSED_BY_POLICY
    shaped = gate.apply_observation_ceiling(payload, session_key=session_key, agent=agent, app=app)
    kept_image = bool(shaped.get(gate.PAYLOAD_SCREENSHOT))
    rebuilt = replace(
        snap,
        heading=(name, bundle_id, str(shaped.get(gate.PAYLOAD_WINDOW_TITLE) or "")),
        elements=tuple(
            _element_from_payload(entry)
            for entry in shaped.get(gate.PAYLOAD_ELEMENTS) or ()
            if isinstance(entry, Mapping)
        ),
        image_path=str(shaped.get(gate.PAYLOAD_SCREENSHOT) or ""),
        # The bytes are dropped alongside the path so ``render`` cannot report a
        # size for an image the model was not given.
        image_jpeg=snap.image_jpeg if kept_image else b"",
        image_width=snap.image_width if kept_image else 0,
        image_height=snap.image_height if kept_image else 0,
    )
    tree = render.render_tree(rebuilt, text_limit=req.text_limit)
    refresh_diff.keep(service.get_shared_service(), snap, tree, session_key=session_key)
    structured.note(rebuilt, tree.shown, text_limit=req.text_limit)
    return _with_notes(tree, shaped), rebuilt


def _element_payload(elem: ElementRec) -> dict[str, Any]:
    """Flatten one record into the ceiling's element shape.

    EVERY field, not just the governable ones. ``frame``, ``traits`` and ``focused``
    are not observation channels the ceiling narrows, but this dict is the ONLY thing
    ``_element_from_payload`` gets to rebuild from, so a field omitted here is a field
    silently deleted from every rendered tree: the lossy-rebuild bug
    ``capture_macos`` was fixed for by switching to ``dataclasses.replace``. Keep this
    in sync with ``ElementRec``; ``test_computer_use_snapshot.py`` asserts the
    round-trip is total so a newly added field cannot be forgotten here.
    """
    return {
        "index": elem.index,
        "role": elem.role,
        "subrole": elem.subrole,
        gate.ELEMENT_TITLE_KEY: elem.title,
        gate.ELEMENT_VALUE_KEY: elem.value,
        "actions": elem.actions,
        "depth": elem.depth,
        "secure": elem.secure,
        "enabled": elem.enabled,
        "frame": elem.frame,
        "traits": elem.traits,
        "focused": elem.focused,
        "on": elem.on,
        "mixed": elem.mixed,
        "described": elem.described,
        "beside_sign": elem.beside_sign,
        "unread": elem.unread,
        "walk_position": elem.walk_position,
        "walk_place": elem.walk_place,
        "containers": elem.containers,
        "identity": elem.identity,
    }


def _element_from_payload(entry: Mapping[str, Any]) -> ElementRec:
    """Rebuild a record from a (possibly narrowed) element mapping.

    Defensive about every field: the mapping has been through the ceiling, which
    replaces values with placeholders and may have been extended by a future
    channel, so a missing or retyped key must not raise inside a render path.
    """
    actions = entry.get("actions")
    traits = entry.get("traits")
    walk_position = entry.get("walk_position")
    walk_place = entry.get("walk_place")
    if not isinstance(walk_place, (list, tuple)):
        walk_place = ()
    identity = entry.get("identity")
    containers = entry.get("containers")
    if not isinstance(containers, (list, tuple)):
        containers = ()
    return ElementRec(
        index=int(entry.get("index") or 0),
        role=str(entry.get("role") or ""),
        subrole=str(entry.get("subrole") or ""),
        title=str(entry.get(gate.ELEMENT_TITLE_KEY) or ""),
        value=str(entry.get(gate.ELEMENT_VALUE_KEY) or ""),
        actions=tuple(str(a) for a in actions) if isinstance(actions, (list, tuple)) else (),
        depth=int(entry.get("depth") or 0),
        secure=bool(entry.get("secure")),
        enabled=bool(entry.get("enabled", True)),
        # A half-read frame is worse than none (see ``snapshot_macos``): only a
        # complete 4-tuple of finite numbers becomes a rect, anything else is None.
        frame=_frame_from_payload(entry.get("frame")),
        traits=tuple(str(t) for t in traits) if isinstance(traits, (list, tuple)) else (),
        focused=bool(entry.get("focused")),
        on=on if isinstance(on := entry.get("on"), bool) else None,
        mixed=entry.get("mixed") is True,
        described=entry.get("described") is True,
        beside_sign=entry.get("beside_sign") is True,
        unread=entry.get("unread") is True,
        walk_position=walk_position if isinstance(walk_position, int) else -1,
        walk_place=tuple(i for i in walk_place if isinstance(i, int)),
        containers=tuple(i for i in containers if isinstance(i, int)),
        identity=identity if isinstance(identity, tuple) and len(identity) == 2 else None,
    )


def _frame_from_payload(raw: Any) -> "tuple[float, float, float, float] | None":
    """Coerce a payload ``frame`` back to a rect, or ``None``.

    Defensive for the same reason as the rest of ``_element_from_payload``: the
    mapping has been through the ceiling and may have been re-typed. A partial or
    non-numeric rect resolves to ``None`` rather than a plausible-looking rectangle
    pointing somewhere else; ``bool`` is excluded explicitly because it is an ``int``
    subclass, and a NaN/inf coordinate is refused because it would render as garbage
    a model might pass to a coordinate click.
    """
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    out: list[float] = []
    for part in raw:
        if isinstance(part, bool) or not isinstance(part, (int, float)):
            return None
        value = float(part)
        if value != value or value in (float("inf"), float("-inf")):
            return None
        out.append(value)
    return (out[0], out[1], out[2], out[3])


def _with_notes(body: str, shaped: Mapping[str, Any]) -> str:
    """Append the ceiling's suppression notes below a rendered body.

    Appended AFTER the renderer's redaction pass on purpose: the notes are this
    package's own static prose (no user data), and running them through redaction
    could only mangle the explanation the model needs to stop retrying.
    """
    notes = tuple(str(note) for note in shaped.get(gate.PAYLOAD_NOTES) or () if str(note))
    if not notes:
        return body
    return "\n".join((body, "", *notes))
