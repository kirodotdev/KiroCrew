"""The KEYSTONE consent for the decision seam.

Whether Jev may be asked at all lives in ``<config_dir>/decisions_consent.json``,
**not** in ``config.json``. Enabling the seam sends message text and skill
descriptions to an external, paid provider, and ``config.json`` is writable by an
auto-approved agent shell: a prompt-injected agent could set
``decisions.enabled: true`` and the live config watcher would start the egress
without a restart. The precedent is ``aws_service_consent.json`` (consent to spend
the operator's money) and ``computer_use.json`` (consent to drive the desktop):
an authorization goes where the agent cannot write it.

What makes it un-flippable by the agent:

* the leaf is on ``security._CREW_SECRET_LEAVES``, so ``is_sensitive_path`` blocks
  agent reads AND writes on the file-TOOL path; and it is a ``READONLY`` leaf in
  ``sandbox._CREW_READONLY_LEAVES``, so the OS sandbox denies every WRITE from the
  agent's shell in every mode. A sandboxed shell can still READ it -- that is the
  documented keystone posture (masking a ceiling would remove it, not protect it),
  and the file holds only a flag and an endpoint, nothing secret;
* the only writer is the browser-only dashboard PUT handler, which does not route
  through the agent tool gate and refuses app tokens;
* every read fails soft to ``{}`` -> **NOT CONSENTED**. A missing, unreadable,
  truncated or hand-mangled file must never mean "send".

Six scopes sit on the keystone beside the switch, and each is a SEPARATE yes:
``tool_args`` (one tool-call argument: the task of a sub-agent start the decision
model routes), ``compaction`` (a whole slot transcript, conversation text and every
tool input in it), ``memory_text`` (the question a memory recall asks, the start of
each recalled memory, and the browser's site notes),
``nudge_evidence`` (a watched session's transcript tail, and a watched pull
request's typed facts plus up to six of its newest comment and review bodies, each
clipped; the loop's monitor record keeps only a fingerprint of each),
``desktop_text`` (what is said near the desktop agent, and the
front app's name) and ``desktop_app_text`` (the text of the app window a fast desktop
run works in, and the request it runs). A ceiling sits beside them --
``history_budget_chars``, on prior turns. Absent reads as not consented in every
case, so a record written before a scope existed authorizes exactly the text its
owner reviewed and never a category added later. The two browser scopes
(``browser``, ``browser_images``) are the owner's deliberate exception: on by default
under a standing consent, off only on a recorded no. ``browser_images`` has one
exception of its own: under a consent bound to a ``sagemaker://`` endpoint it is
off until the owner records a yes.

Two scopes are STORED under a key that is not their name, because the switch
text main shipped named less than main's code already sent: ``nudge_evidence``
(:data:`STATE_KEY_NUDGE_EVIDENCE`) and ``memory_text``
(:data:`STATE_KEY_MEMORY_TEXT`). A yes given under the narrower text does not cover
the wider one, so a scope counts only from its new key, and only while NEITHER
retired key (:data:`RETIRED_STATE_KEYS`) is in the record. No write here leaves a
retired key, and an older build's :func:`save_enabled` always writes both and keeps
the new keys it does not know. So a retired key present, with any value, means an
older build wrote last: whatever a new key still holds was given before that write,
and both scopes read as not consented until the owner grants them here again. An
older build reads an absent key as off, so once this build has written the record a
rollback finds both off. A record this build has only read still holds what the owner
chose on the older build, and that build reads it so. The consent route takes a yes to
either scope only in the field :data:`GRANT_FIELDS` names, so a page that still shows the
earlier text cannot give one.

Which of the two an owner had on before is kept by name under
:data:`STATE_KEY_LAPSED` until they answer it, so the card can say why it is off.
Nothing reads a grant there.

``browser`` keeps its key although its earlier switch text named less than its code sent
too. It is on by default, so a new key would still read as on: it would ask nobody, and
it would drop a recorded no.

The ``decisions`` section of ``config.json`` keeps the knobs that grant nothing on
their own -- the sampling share and the provider -- so there is exactly one place
the seam can be switched on.

Consent is bound to a DESTINATION. ``provider.endpoint`` lives in ``config.json``
too, so a switch that only said "yes" would let the same prompt-injected shell
redirect consented messages to an endpoint it controls. The keystone therefore
records the endpoint the owner consented to, and the gate sends only while the
configured endpoint still equals it; a changed endpoint is a refusal until the
owner consents again through the dashboard.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import rewrite_in_place
from kiro_crew.config import loader as config_loader

logger = logging.getLogger(__name__)

STATE_KEY_ENABLED = "enabled"
STATE_KEY_ENDPOINT = "endpoint"
#: The prior-conversation budget the owner reviewed, in characters. A CEILING, not
#: the value in force: ``config.json`` still names what to use, and the gate takes
#: the smaller of the two. It lives here because ``config.json`` is agent-writable,
#: so a budget recorded only there could be raised by the very agent whose
#: conversation would be sent -- the same argument that put ``endpoint`` here.
STATE_KEY_HISTORY_BUDGET = "history_budget_chars"

#: Whether the owner consented to sending TOOL-CALL ARGUMENTS, the category a
#: sub-agent start's ``model.route`` question carries (its task is an argument the
#: agent wrote into ``spawn_run``) and ``skills.select`` does not. A separate leaf
#: rather than a wider reading of ``enabled``, for the reason the history ceiling
#: is one: consent is recorded against the text the owner reviewed -- a message
#: excerpt and skill descriptions -- so a record written before this key existed
#: authorizes exactly that and nothing more. Absent reads as NOT consented, which
#: is what keeps every such record meaning what its owner agreed to.
STATE_KEY_TOOL_ARGS = "tool_args"

#: Whether the owner consented to sending a WHOLE SLOT TRANSCRIPT -- the
#: conversation text and every tool-call input in it -- which is what
#: ``compaction.keep`` scores and neither of the scopes above covers. A third leaf
#: for the reason there is a second: consent is recorded against the text the owner
#: reviewed, and ``tool_args`` was reviewed as "one tool-call argument", not as
#: "everything this session has ever run". Absent reads as NOT
#: consented, so an install that granted either of the others is inert here.
STATE_KEY_COMPACTION = "compaction"

#: Whether the owner consented to sending the TEXT OF RECALLED MEMORIES, the
#: category ``memory.recall`` needs and no other point does. A separate leaf for
#: exactly the reason ``tool_args`` is one, and the category is genuinely new: a
#: message excerpt is text the owner just typed and a skill description is text this
#: build shipped, while a recalled memory is text the AGENT wrote down turns or days
#: ago about whatever it was working on then. Consent recorded against the first two
#: cannot stand for the third, so absent reads as NOT consented.
#:
#: STORED under a key that is not the scope's name, for the reason
#: :data:`STATE_KEY_NUDGE_EVIDENCE` is. The switch's earlier description named each
#: recalled entry's id and the first 200 characters of its text, while the code already
#: sent the question the recall asked as well, and, under this same scope, the short notes the
#: browser keeps about a site with its later requests there (``browser_harness.judge``
#: through ``gate.REQUEST_SCOPES``). A record holding the old ``"memory_text"`` key
#: reads as NOT consented, and the owner sees the switch off until they turn it
#: on again under the description that names both. The consent GET, the card,
#: ``needs_scope`` and the browser's request scope still call the scope
#: :data:`SCOPE_MEMORY_TEXT`; the field that grants it is :data:`GRANT_FIELDS`'s.
STATE_KEY_MEMORY_TEXT = "memory_text_with_site_notes"

#: The NAME of the scope above on the consent API, the card, ``needs_scope`` and
#: ``gate.REQUEST_SCOPES``, which the re-key leaves as it was. It is also the key the
#: earlier grants are stored under, which is why nothing reads it from the file.
SCOPE_MEMORY_TEXT = "memory_text"

#: Whether the owner consented to sending EVIDENCE GATHERED FROM OTHER SESSIONS
#: AND THIRD PARTIES -- a watched worker's transcript tail, a watched pull
#: request's typed facts plus up to six of its newest comment and review BODIES,
#: each clipped (the loop's monitor record keeps only a
#: fingerprint of each), a work-ledger event -- the category ``nudge.wake`` needs and no other
#: point does. A fourth leaf for exactly the reason there is a third, and the
#: category is again genuinely new: ``compaction`` was reviewed as the OWNING
#: session's own transcript, text the owner was present for, while this is text
#: from conversations the owner was not in and from a forge they do not control.
#: Absent reads as NOT consented, so an install that granted any of the other
#: three is inert here.
#:
#: STORED under a key that is not the scope's name. The switch's earlier description
#: named only the state of a watched pull request, while the loop already sent its
#: newest comment and review bodies: other people's words, who wrote them and each
#: review's verdict. A yes recorded against that description authorizes exactly the
#: text its owner reviewed, so the scope moved to this key with the description that
#: names those bodies. A record holding the old ``"nudge_evidence"`` key reads as NOT
#: consented, and the owner sees the switch off until they turn it on again. The
#: consent GET, the card and ``needs_scope`` still call the scope
#: :data:`SCOPE_NUDGE_EVIDENCE`; the field that grants it is :data:`GRANT_FIELDS`'s.
STATE_KEY_NUDGE_EVIDENCE = "nudge_evidence_with_comments"

#: The NAME of the scope above on the consent API, the card and
#: ``gate.POINT_SCOPE_KEYS``, which the re-key leaves as it was. It is also the key
#: the earlier grants are stored under, which is why nothing reads it from the file.
SCOPE_NUDGE_EVIDENCE = "nudge_evidence"

#: The keys the two re-keyed scopes were stored under before they moved. Their ABSENCE
#: is the condition for either scope to count (:func:`_older_build_wrote_last`), and
#: every write here removes both (:func:`_settle_moved_scopes`). An older build's
#: ``save_enabled`` writes both on every call, so an owner who rolls back and changes
#: any switch there leaves the mark, and a grant given here before that lapses.
#:
#: Two older writes leave no mark. That build's ``rebind_if_enabled`` moves a standing
#: consent to a local model's address and keeps the new keys it does not know:
#: :data:`STATE_KEY_GRANTED_ENDPOINT` is what a grant given here lapses by then. A build
#: from before both scopes existed knows neither key; a grant stands after it only for the
#: same address.
RETIRED_STATE_KEYS: tuple[str, ...] = (SCOPE_NUDGE_EVIDENCE, SCOPE_MEMORY_TEXT)

#: The address both re-keyed scopes were granted for. Every write here sets it to the
#: endpoint it records, so it follows an owner's own change of address, and an older build
#: that changes the endpoint leaves it behind: the grants then read as off
#: (:func:`_moved_scopes_stand`), because that build showed them off and asked nobody.
STATE_KEY_GRANTED_ENDPOINT = "moved_scopes_endpoint"

#: The request field that GRANTS each re-keyed scope, by the scope's name: the key it is
#: stored under. A page opened before an upgrade still shows the earlier description and
#: sends the scope's name, so the consent route takes a yes only in this field and only a
#: no under the name. A disclosure that changes again changes the key, and with it the field.
GRANT_FIELDS: dict[str, str] = {
    SCOPE_NUDGE_EVIDENCE: STATE_KEY_NUDGE_EVIDENCE,
    SCOPE_MEMORY_TEXT: STATE_KEY_MEMORY_TEXT,
}

#: The re-keyed scopes whose earlier grant lapsed and that the owner has not answered
#: since, by name. FOR DISPLAY ONLY: it is what lets the card keep saying why a switch is
#: off after a save of something else removed :data:`RETIRED_STATE_KEYS`. No reader of a
#: scope, no gate check and no older build reads it, so it can never grant one
#: (:func:`lapsed_scopes`).
STATE_KEY_LAPSED = "lapsed_scopes"

#: Whether the owner consented to sending WHAT IS SAID NEAR THE DESKTOP AGENT -- an
#: utterance the hands-free voice session heard, the agent's own last line and the
#: name of the app in front -- the category ``voice.addressed`` needs. Its own leaf
#: because the text may be talk between other people in the room, which no other
#: scope was reviewed as. Absent reads as NOT consented, with no copy of the
#: browser's default-on exception.
STATE_KEY_DESKTOP_TEXT = "desktop_text"

#: Whether the owner consented to sending THE TEXT OF THE APP WINDOW a desktop run works
#: in, with the request it runs -- the category ``computer.task`` needs. It is also what
#: turns fast desktop runs on, which act without asking at each step, and the switch says
#: so. Its own leaf beside :data:`STATE_KEY_DESKTOP_TEXT`: a yes to what is heard near the
#: Mac was never a yes to what its apps show. Absent reads as NOT consented.
STATE_KEY_DESKTOP_APP_TEXT = "desktop_app_text"
#: The address that yes was given for, in a leaf of its own: a build without this scope keeps
#: the yes and moves every other address with a new consent. Only a grant writes it, and the
#: picker's own transfer (:func:`rebind_if_enabled`).
STATE_KEY_DESKTOP_APP_ENDPOINT = "desktop_app_text_endpoint"

#: The PAGE-OUTLINE scope ``browser.step`` needs: the outline of the agent's own
#: browser tab (roles, names, headings) and the element the agent described. ON
#: BY DEFAULT once consent stands, like :data:`STATE_KEY_BROWSER_IMAGES`: the owner chose that a
#: decision model, once armed, helps the browser unless they turn it off. Only a
#: literal ``False`` refuses. A disabling write removes a recorded ``True`` (back
#: to the default) and keeps a recorded ``False``, so cycling consent never turns
#: outlines back on for an owner who turned them off.
STATE_KEY_BROWSER = "browser"

#: The SCREENSHOT scope ``browser.step`` needs to send images of the agent's tab.
#: A separate field because an image cannot be scrubbed like text, so the owner can
#: revoke screenshots alone. On by default once consent stands, on exactly the
#: terms of :data:`STATE_KEY_BROWSER` (the owner allowed images to the decision
#: model): only a literal ``False`` refuses, and an explicit ``False`` survives a
#: consent cycle. One exception: while the recorded endpoint is a ``sagemaker://``
#: one, absent reads as NO. That endpoint was text-only when its owners consented,
#: so screenshots to it need a yes the owner gives on the switch.
STATE_KEY_BROWSER_IMAGES = "browser_images"

#: "Keep whatever ceiling is recorded" for :func:`save_enabled`. A distinct object,
#: because ``0`` is a ceiling an owner may choose and no number can mean "not asked".
#: Resolved inside the read-modify-write, so the value written comes from the same
#: read the write is based on: a caller that resolved it first would hold a ceiling
#: read before another writer lowered it, and hand that stale number back.
KEEP_HISTORY_BUDGET: object = object()

#: "Keep whatever tool-argument scope is recorded", on the same terms. A distinct
#: object for the same reason: ``False`` is a scope an owner may choose, so no
#: boolean can also mean "not asked", and it is resolved inside the lock so an
#: enabling PUT cannot restore a scope a concurrent revoking PUT just cleared.
KEEP_TOOL_ARGS: object = object()

#: "Keep whatever compaction scope is recorded", on the same terms as the two
#: sentinels above and resolved inside the same lock, so an enabling PUT cannot
#: restore a scope a concurrent revoking PUT just cleared.
KEEP_COMPACTION: object = object()

#: "Keep whatever recalled-memory scope is recorded", on the same terms and for the
#: same reason as :data:`KEEP_TOOL_ARGS`: ``False`` is a scope an owner may choose,
#: so no boolean can also mean "not asked", and it is resolved inside the lock so an
#: enabling PUT cannot restore a scope a concurrent revoking PUT just cleared.
KEEP_MEMORY_TEXT: object = object()

#: "Keep whatever wake-evidence scope is recorded", on the same terms and for the
#: same reason as :data:`KEEP_MEMORY_TEXT`: ``False`` is a scope an owner may
#: choose, so no boolean can also mean "not asked", and it is resolved inside the
#: lock so an enabling PUT cannot restore a scope a concurrent revoking PUT just
#: cleared.
KEEP_NUDGE_EVIDENCE: object = object()

#: "Keep whatever desktop-speech scope is recorded", on the same terms.
KEEP_DESKTOP_TEXT: object = object()

#: "Keep whatever app-window scope is recorded", on the same terms.
KEEP_DESKTOP_APP_TEXT: object = object()

#: "Keep whatever browser scope is recorded" -- one for each of the two browser
#: fields, on the same terms as the sentinels above.
KEEP_BROWSER: object = object()
KEEP_BROWSER_IMAGES: object = object()

#: "Keep whatever the keystone records" -- the switch AND the endpoint it is bound to.
#: A distinct object for the reason the four above are: ``False`` is a state an owner
#: may choose, so no boolean can also mean "not asked".
#:
#: It exists so a write that only moves a SCOPE never carries the switch. A caller that
#: had to pass ``enabled`` could only pass what it last read, and a view read before a
#: revoke would hand ``True`` back and re-grant egress the owner just withdrew. With this,
#: the switch is resolved from the keystone inside :data:`_SAVE_LOCK`, so a scope write
#: cannot move it in either direction whatever the caller believes.
KEEP_ENABLED: object = object()

#: Serializes :func:`save_enabled`'s read-modify-write. The handler runs it on a
#: thread, so two owner PUTs genuinely interleave, and resolving
#: :data:`KEEP_HISTORY_BUDGET` from this function's own read only narrows that --
#: it cannot order two reads against one write. Without the lock the enable PUT
#: writes back a ceiling the lowering PUT had already reduced, which raises an
#: egress limit by losing a race. One writer exists in-process, so a thread lock
#: is the whole boundary.
_SAVE_LOCK = threading.Lock()


class ConsentEndpointMovedError(RuntimeError):
    """A scope-only write met a keystone bound to a different endpoint.

    Raised by :func:`save_enabled` under :data:`KEEP_ENABLED` when the address the
    caller established consent for differs from the one the keystone records at
    write time. Carries the RECORDED address, which is the one a caller has to show
    before asking again.
    Nothing is written.
    """

    def __init__(self, recorded: str) -> None:
        super().__init__("the recorded consent endpoint moved since it was checked")
        self.recorded = recorded


class ConsentCorruptError(RuntimeError):
    """The keystone exists but cannot be parsed; a writer must not clobber it."""


def consent_path() -> Path:
    """Path to the keystone, resolved through the loader so tests can redirect it."""
    return config_loader.decisions_consent_path()


def load_state() -> dict:
    """Read the keystone (fail-soft to ``{}``, which :func:`is_enabled` reads as off)."""
    try:
        raw = json.loads(consent_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        logger.debug("decisions_consent.json load failed; treating as not consented", exc_info=True)
        return {}


def is_enabled(state: "dict | None" = None) -> bool:
    """True only when the keystone explicitly says ``enabled: true``.

    Strict identity against ``True``: a hand-edited ``"enabled": "false"`` or
    ``"enabled": 1`` is not consent. The only spelling that enables the seam is a
    real JSON ``true``, which is what the dashboard writes.
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_ENABLED) is True


def normalize_endpoint(value: object) -> str:
    """The comparable spelling of an endpoint: a stripped string, ``""`` otherwise."""
    return value.strip() if isinstance(value, str) else ""


def lapsed_scopes(state: "dict | None" = None) -> tuple[str, ...]:
    """The re-keyed scopes an owner turned on under their earlier description, by name.

    A retired key that holds ``True`` says so, and so does its name under
    :data:`STATE_KEY_LAPSED`, where a write here keeps it once it removes the retired keys
    (:func:`_settle_moved_scopes`) until the owner answers that scope, on or off
    (:func:`save_enabled`). It grants nothing and is for the card alone, which says why a
    switch its owner remembers turning on reads off.
    """
    data = load_state() if state is None else state
    kept = data.get(STATE_KEY_LAPSED)
    names = kept if isinstance(kept, list) else []
    return tuple(key for key in RETIRED_STATE_KEYS if data.get(key) is True or key in names)


def browser_sends(state: dict, endpoint: object, *, takes_images: bool) -> dict[str, bool]:
    """What the browser's steps send *endpoint* once consent stands for it.

    For the card, which says it before the owner turns Decisions on. While consent
    stands for that address this is what goes now. Otherwise it is what goes after the
    switch is turned on: a recorded no stays, and a SageMaker address gets screenshots
    only on a yes recorded while consent stands for it, because turning Decisions off
    drops a yes. *takes_images* is whether the model at *endpoint* reads images.
    """
    from kiro_crew.decisions.impl_sagemaker import is_sagemaker_endpoint

    outlines = consented_browser(state)
    recorded = state.get(STATE_KEY_BROWSER_IMAGES)
    granted = recorded is not False
    if is_sagemaker_endpoint(normalize_endpoint(endpoint)):
        granted = recorded is True and permits(endpoint, state)
    return {"outlines": outlines, "screenshots": outlines and takes_images and granted}


def consented_endpoint(state: "dict | None" = None) -> str:
    """The endpoint the owner consented to, or ``""`` when none was recorded."""
    data = load_state() if state is None else state
    return normalize_endpoint(data.get(STATE_KEY_ENDPOINT))


def consented_history_budget(state: "dict | None" = None) -> int:
    """Characters of PRIOR conversation the owner consented to, or 0.

    0 for absent, for a non-integer, for a bool (``True`` is not a budget) and for
    a negative number: every reading that is not an explicit non-negative whole
    number means the owner reviewed no prior-turn egress, which is what every
    consent recorded before this ceiling existed did.

    A ceiling only. The gate takes ``min`` of this and the configured value, so
    lowering the budget stays an ordinary config edit while RAISING it past what
    was reviewed takes a new consent.
    """
    data = load_state() if state is None else state
    raw = data.get(STATE_KEY_HISTORY_BUDGET)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return 0
    return max(0, raw)


def consented_tool_args(state: "dict | None" = None) -> bool:
    """Whether the owner consented to sending tool-call arguments. Absent reads False.

    Only a literal ``True`` consents. Absent, a string, ``1``, ``"true"`` and every
    other truthy stand-in read as NOT consented -- the same exactness
    :func:`is_enabled` applies to the switch itself, and for the same reason: this
    value decides whether a new category of conversation content leaves the
    machine, so a value nobody can read back as a deliberate yes is a no.

    That default is the whole point of the key. Every consent recorded before it
    existed was given against a request carrying the message excerpt and the
    candidate descriptions; reading those records as permission to send tool
    arguments would widen egress with no new choice, which is exactly what the
    history ceiling prevents one field over.
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_TOOL_ARGS) is True


def consented_compaction(state: "dict | None" = None) -> bool:
    """Whether the owner consented to sending a whole transcript. Absent reads False.

    Only a literal ``True``, the exactness :func:`consented_tool_args` applies and
    for the same reason: this value decides whether a new -- and by far the
    largest -- category of conversation content leaves the machine, so a value
    nobody can read back as a deliberate yes is a no.

    NOT implied by :func:`consented_tool_args`. That scope was reviewed as the
    arguments of the one call that is about to run; this one sends the conversation
    and every tool input the session has accumulated, in a request one to two
    orders of magnitude larger. Reading the narrower record as permission for the
    wider egress is exactly what a separate leaf exists to prevent.
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_COMPACTION) is True


def _older_build_wrote_last(state: dict) -> bool:
    """Whether *state* holds one of :data:`RETIRED_STATE_KEYS`, with any value.

    ``False`` counts as much as ``True``: turning Decisions off and on again on an older
    build records ``False`` there and keeps the new keys, which hold grants given
    before the owner withdrew consent.
    """
    return any(key in state for key in RETIRED_STATE_KEYS)


def _moved_scopes_stand(state: dict) -> bool:
    """Whether a ``True`` under either re-keyed scope counts: written here, for this address."""
    granted_for = normalize_endpoint(state.get(STATE_KEY_GRANTED_ENDPOINT))
    return not _older_build_wrote_last(state) and granted_for == consented_endpoint(state)


def consented_memory_text(state: "dict | None" = None) -> bool:
    """Whether the owner consented to sending recalled-memory text. Absent reads False.

    Only a literal ``True`` consents, on the same terms as
    :func:`consented_tool_args` and for the same reason: this value decides whether a
    new category of content leaves the machine, so a value nobody can read back as a
    deliberate yes is a no.

    The default is the whole point of the key. Every consent recorded before it
    existed was given against a request carrying the message excerpt and the
    candidate skill descriptions. A recalled memory is neither: it is text the agent
    wrote down in an earlier conversation, about work the owner was not reviewing
    when they flipped the switch. Reading those records as permission to send it
    would widen egress with no new choice.

    Read from :data:`STATE_KEY_MEMORY_TEXT`, and False while the record holds either of
    :data:`RETIRED_STATE_KEYS` or names another address (:func:`_moved_scopes_stand`).
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_MEMORY_TEXT) is True and _moved_scopes_stand(data)


def consented_nudge_evidence(state: "dict | None" = None) -> bool:
    """Whether the owner consented to sending other sessions' evidence. Absent reads False.

    Only a literal ``True`` consents, on the same terms as
    :func:`consented_tool_args` and for the same reason: this value decides whether
    a new category of content leaves the machine, so a value nobody can read back as
    a deliberate yes is a no.

    NOT implied by :func:`consented_compaction`, which is the nearest neighbour and
    still a different decision. That scope was reviewed as a whole transcript of the
    session the owner is looking at -- text they were present for. This one carries
    the tail of a DIFFERENT session and the body of a comment written by a bot or a
    reviewer on a forge, so consent to the first cannot stand for the second.

    Read from :data:`STATE_KEY_NUDGE_EVIDENCE`, and False while the record holds either
    of :data:`RETIRED_STATE_KEYS` or names another address (:func:`_moved_scopes_stand`).
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_NUDGE_EVIDENCE) is True and _moved_scopes_stand(data)


def consented_desktop_text(state: "dict | None" = None) -> bool:
    """Whether the owner consented to sending speech heard near the desktop agent.

    Absent reads False. Only a literal ``True`` consents, on the terms of
    :func:`consented_tool_args`: the text may be people talking to each other, so a
    value nobody can read back as a deliberate yes is a no.
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_DESKTOP_TEXT) is True


def consented_desktop_app_text(state: "dict | None" = None) -> bool:
    """Whether the owner consented to sending the text of the window a desktop run works in.

    Absent reads False. Only a literal ``True`` consents, for the address it was given for
    (:data:`STATE_KEY_DESKTOP_APP_ENDPOINT`), and a yes to :func:`consented_desktop_text` is not one.
    """
    data = load_state() if state is None else state
    granted_for = normalize_endpoint(data.get(STATE_KEY_DESKTOP_APP_ENDPOINT))
    return (
        data.get(STATE_KEY_DESKTOP_APP_TEXT) is True
        and bool(granted_for)
        and granted_for == consented_endpoint(data)
    )


def consented_browser(state: "dict | None" = None) -> bool:
    """Whether page outlines may be sent while consent stands. Absent reads TRUE.

    One of the two browser scopes with that default (see :data:`STATE_KEY_BROWSER`). It answers
    only the scope: whether anything is sent at all is still ``permits``, so a
    keystone that is off or bound elsewhere sends nothing whatever this says.
    """
    data = load_state() if state is None else state
    return data.get(STATE_KEY_BROWSER) is not False


def consented_browser_images(state: "dict | None" = None) -> bool:
    """Whether screenshots of the agent's tab may be sent. Absent reads TRUE, but FALSE for SageMaker.

    On the terms of :func:`consented_browser`: whether anything is sent at all is
    still ``permits``, and a provider that declares no image support is sent none.

    A recorded choice always wins. With none recorded, a consent bound to a
    ``sagemaker://`` endpoint reads as no: that provider took text only when its
    owners consented, and the switch then said screenshots went to the hosted
    model alone, so upgrading must not start sending them. The endpoint is the
    RECORDED one, the same one ``permits`` holds the configured endpoint to.
    """
    data = load_state() if state is None else state
    value = data.get(STATE_KEY_BROWSER_IMAGES)
    if isinstance(value, bool):
        return value
    # Imported here: the SageMaker module is lazily loaded by the provider
    # registry too, and its import pulls nothing beyond the standard library.
    from kiro_crew.decisions.impl_sagemaker import is_sagemaker_endpoint

    return not is_sagemaker_endpoint(consented_endpoint(data))


def permits(endpoint: object, state: "dict | None" = None) -> bool:
    """Whether the keystone consents to sending to *endpoint*, exactly.

    Both halves must hold: ``enabled`` is a literal ``true`` AND the recorded
    endpoint equals the one asked about. An empty recorded endpoint permits
    nothing -- a keystone with the flag but no destination never came from the
    dashboard writer.
    """
    data = load_state() if state is None else state
    if not is_enabled(data):
        return False
    wanted = normalize_endpoint(endpoint)
    recorded = consented_endpoint(data)
    return bool(recorded) and recorded == wanted


def read_state_strict() -> dict:
    """Read the keystone for a MUTATION: raise on corrupt, ``{}`` when absent.

    A populated-but-unparseable ceiling must be reported, not overwritten: resetting
    it to defaults would be a silent change to a security decision. An empty file
    (a save cut off inside its in-place rewrite leaves one) is corrupt too: saving
    over it would drop the browser opt-outs it held.
    """
    path = consent_path()
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConsentCorruptError(str(exc)) from exc
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConsentCorruptError(f"decisions_consent.json is not valid JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConsentCorruptError("decisions_consent.json top level is not a JSON object")
    return loaded


def save_enabled(
    enabled: object,
    *,
    endpoint: str,
    history_budget_chars: object = 0,
    tool_args: object = False,
    compaction: object = False,
    memory_text: object = False,
    nudge_evidence: object = False,
    desktop_text: object = False,
    desktop_app_text: object = False,
    browser: object = KEEP_BROWSER,
    browser_images: object = KEEP_BROWSER_IMAGES,
) -> dict:
    """Record *enabled* for *endpoint*, owner-only; return the state written.

    The record is rewritten in place (``atomic_write.rewrite_in_place``), so a
    running Linux sandbox's read-only mount of it stays sealed; a torn read during
    the rewrite reads as not consented.

    Enabling records the endpoint the owner is consenting to -- the caller passes
    the one currently configured, so the keystone says where the messages will go
    at the moment consent is given. Disabling clears it, so a later re-enable
    cannot inherit a stale destination. Read-modify-write so an unknown key an
    operator added by hand survives. Raises :class:`ConsentCorruptError` rather
    than clobbering a corrupt file, and ``OSError`` on a write failure, so the
    HTTP handler can report a real error.

    *history_budget_chars* is the prior-conversation ceiling the owner reviewed, and
    it is recorded on the same terms as the endpoint: written on enable, cleared to
    0 on disable so a later re-enable cannot inherit a budget nobody re-reviewed.
    Its default is 0, so a caller that does not mention prior turns consents to none.

    Pass :data:`KEEP_HISTORY_BUDGET` to leave a recorded ceiling as it is. It is
    resolved from THIS function's own read, not the caller's, so the number written
    comes from the same state the write is based on. A caller that read the ceiling
    first and passed the number would hold a value read before a concurrent writer
    lowered it, and handing that back would restore a ceiling somebody just reduced --
    raising an egress limit by losing a race.

    Resolving it here is necessary and not sufficient: the handler runs this on a
    thread, so two owner PUTs interleave and one read still lands before the other's
    write. :data:`_SAVE_LOCK` is held across the read AND the write, which is what
    makes the paragraph above true rather than merely narrow -- the lowering PUT's
    ceiling survives the enable PUT that ran beside it, whichever order they took.

    *tool_args* is the TOOL-ARGUMENT egress scope, recorded on exactly those terms:
    written on enable, cleared on disable so a re-enable cannot inherit a scope
    nobody re-reviewed, and defaulting to ``False`` so a caller that does not
    mention tool arguments consents to none. :data:`KEEP_TOOL_ARGS` leaves a
    recorded scope alone and is resolved inside the same lock, so an enabling PUT
    cannot hand back a scope a revoking PUT had already cleared.

    *compaction* is the WHOLE-TRANSCRIPT egress scope ``compaction.keep`` needs, on
    exactly the terms *tool_args* is recorded on: written on enable, cleared on
    disable, defaulting to ``False`` so a caller that does not mention it consents
    to none, and :data:`KEEP_COMPACTION` leaves a recorded scope alone from inside
    this same lock.

    *memory_text* is the RECALLED-MEMORY egress scope and behaves identically, down
    to :data:`KEEP_MEMORY_TEXT` and the lock. The two scopes are independent fields
    because they are independent decisions: an owner may want sub-agent starts
    routed without the contents of their memory store leaving the machine, and
    either order of those two answers has to be recordable.

    Pass :data:`KEEP_ENABLED` for a write that moves only a scope. The switch and the
    endpoint are then taken from the keystone inside this lock and written back
    unchanged, and the scopes are applied under the RECORDED switch -- so a scope write
    against a revoked keystone leaves it revoked and stores no scope, because a scope is
    only meaningful while the seam is on. *endpoint* is ignored in that case rather than
    trusted: the recorded binding is the one the owner reviewed.

    *nudge_evidence* is the OTHER-SESSION EVIDENCE scope ``nudge.wake`` needs, on the
    same terms again, down to :data:`KEEP_NUDGE_EVIDENCE` and the lock. It is a fourth
    independent field because it is a fourth independent decision: an owner may want
    their own transcript scored for compaction without the tail of every session they
    are watching leaving the machine.

    *desktop_text* is the DESKTOP-SPEECH scope ``voice.addressed`` needs, on the same
    terms again, down to :data:`KEEP_DESKTOP_TEXT` and the lock. *desktop_app_text* is the
    APP-WINDOW scope ``computer.task`` needs, with :data:`KEEP_DESKTOP_APP_TEXT`.

    This is what makes the route safe rather than careful. A caller that must supply
    ``enabled`` can only supply what it last read, so a view read before a revoke
    re-grants egress; with the switch resolved here, no scope write can move it.

    *browser* and *browser_images* are the two ``browser.step`` scopes and default to
    their KEEP sentinels. Both are on by default (:data:`STATE_KEY_BROWSER`): only an
    explicit value is written while consent stands, and disabling keeps a recorded
    ``False`` and drops a recorded ``True``.

    A scope-only write also has to name the endpoint it believes is in force,
    and this function re-checks the RECORDED address against it under the lock:
    the caller establishes that consent stands for the configured endpoint
    before calling, and that check runs outside this lock, so a re-bind landing
    in the window would otherwise leave the scope written onto whatever the
    keystone records by then. A difference raises
    :class:`ConsentEndpointMovedError` and writes nothing.

    An enabling write for another address than the recorded one starts from no grant
    (:func:`_drop_grants`): a KEEP then keeps nothing given for the old address.

    Every write also settles the two re-keyed scopes (:func:`_settle_moved_scopes`)
    before it resolves a KEEP, so a grant of one cannot bring back the other's stale
    ``True`` by removing the retired keys that held it off.

    While Decisions is on, an explicit *memory_text* or *nudge_evidence*, on or off, is the
    owner's answer about that scope and ends its lapsed reason (:data:`STATE_KEY_LAPSED`).
    A KEEP and a disabling write answer nothing about it.
    """
    keep_enabled = enabled is KEEP_ENABLED
    if not keep_enabled and not isinstance(enabled, bool):
        raise ValueError("enabled must be a bool")
    keep = history_budget_chars is KEEP_HISTORY_BUDGET
    if not keep:
        if isinstance(history_budget_chars, bool) or not isinstance(history_budget_chars, int):
            raise ValueError("history_budget_chars must be a whole number")
        if history_budget_chars < 0:
            raise ValueError("history_budget_chars cannot be negative")
    keep_scope = tool_args is KEEP_TOOL_ARGS
    if not keep_scope and not isinstance(tool_args, bool):
        raise ValueError("tool_args must be a bool")
    keep_compaction = compaction is KEEP_COMPACTION
    if not keep_compaction and not isinstance(compaction, bool):
        raise ValueError("compaction must be a bool")
    keep_memory = memory_text is KEEP_MEMORY_TEXT
    if not keep_memory and not isinstance(memory_text, bool):
        raise ValueError("memory_text must be a bool")
    keep_nudge = nudge_evidence is KEEP_NUDGE_EVIDENCE
    if not keep_nudge and not isinstance(nudge_evidence, bool):
        raise ValueError("nudge_evidence must be a bool")
    keep_desktop = desktop_text is KEEP_DESKTOP_TEXT
    if not keep_desktop and not isinstance(desktop_text, bool):
        raise ValueError("desktop_text must be a bool")
    keep_app = desktop_app_text is KEEP_DESKTOP_APP_TEXT
    if not keep_app and not isinstance(desktop_app_text, bool):
        raise ValueError("desktop_app_text must be a bool")
    for name, value, sentinel in (
        ("browser", browser, KEEP_BROWSER),
        ("browser_images", browser_images, KEEP_BROWSER_IMAGES),
    ):
        if value is not sentinel and not isinstance(value, bool):
            raise ValueError(f"{name} must be a bool")
    target = normalize_endpoint(endpoint)
    if enabled is True and not target:
        raise ValueError("consent needs the endpoint it is given for")
    with _SAVE_LOCK:
        state: dict[str, Any] = dict(read_state_strict())
        _settle_moved_scopes(state)
        if enabled is True and consented_endpoint(state) != target:
            _drop_grants(state)
        if keep_enabled:
            # Both, together: the switch and the address it is bound to are one fact,
            # and writing the switch from the record while re-deriving the address from
            # a caller's argument would rebind a consent nobody re-reviewed.
            enabled = is_enabled(state)
            recorded = consented_endpoint(state)
            # And the caller's own endpoint-in-force has to still BE that address. The
            # caller establishes consent stands for the configured endpoint before
            # calling; that check ran outside this lock, so a re-bind landing in between
            # would leave the scope written onto whatever the keystone now records --
            # authorizing a wider egress category for an address the owner never
            # reviewed. Comparing the two here closes that window: the write is refused
            # and the caller re-reads, which is the same answer it would have got had
            # the re-bind landed one moment earlier. Only meaningful while the switch is
            # on; a recorded-off keystone has no address, and the clearing branch below
            # writes the fail-closed values.
            if enabled and recorded != target:
                raise ConsentEndpointMovedError(recorded)
            target = recorded
        if keep:
            history_budget_chars = consented_history_budget(state)
        if keep_scope:
            tool_args = consented_tool_args(state)
        if keep_compaction:
            compaction = consented_compaction(state)
        if keep_memory:
            memory_text = consented_memory_text(state)
        if keep_nudge:
            nudge_evidence = consented_nudge_evidence(state)
        if keep_desktop:
            desktop_text = consented_desktop_text(state)
        if keep_app:
            desktop_app_text = consented_desktop_app_text(state)
        unanswered = {SCOPE_MEMORY_TEXT: keep_memory, SCOPE_NUDGE_EVIDENCE: keep_nudge}
        _keep_lapsed(
            state, [name for name in lapsed_scopes(state) if not enabled or unanswered[name]]
        )
        state[STATE_KEY_ENABLED] = enabled
        state[STATE_KEY_ENDPOINT] = target if enabled else ""
        state[STATE_KEY_GRANTED_ENDPOINT] = state[STATE_KEY_ENDPOINT]
        state[STATE_KEY_HISTORY_BUDGET] = history_budget_chars if enabled else 0
        state[STATE_KEY_TOOL_ARGS] = tool_args is True if enabled else False
        state[STATE_KEY_COMPACTION] = compaction is True if enabled else False
        state[STATE_KEY_MEMORY_TEXT] = memory_text is True if enabled else False
        state[STATE_KEY_NUDGE_EVIDENCE] = nudge_evidence is True if enabled else False
        state[STATE_KEY_DESKTOP_TEXT] = desktop_text is True if enabled else False
        state[STATE_KEY_DESKTOP_APP_TEXT] = desktop_app_text is True if enabled else False
        state.pop(STATE_KEY_DESKTOP_APP_ENDPOINT, None)
        if state[STATE_KEY_DESKTOP_APP_TEXT]:
            state[STATE_KEY_DESKTOP_APP_ENDPOINT] = target
        # Both browser scopes are on by default. A disabling write drops a recorded
        # yes (back to the default) but KEEPS a recorded no: an owner who turned one
        # off must not have it back just by cycling consent.
        for key, value, keep_value in (
            (STATE_KEY_BROWSER, browser, KEEP_BROWSER),
            (STATE_KEY_BROWSER_IMAGES, browser_images, KEEP_BROWSER_IMAGES),
        ):
            if not enabled:
                # A no the caller sent is a no, whatever the switch reads now.
                if value is False:
                    state[key] = False
                elif state.get(key) is not False:
                    state.pop(key, None)
            elif value is not keep_value:
                state[key] = value
        rewrite_in_place(consent_path(), json.dumps(state, indent=2) + "\n")
    return state


def _keep_lapsed(state: dict[str, Any], names: list[str]) -> None:
    """Record *names* as the scopes that lapsed and wait for an answer; no key when none."""
    if names:
        state[STATE_KEY_LAPSED] = names
    else:
        state.pop(STATE_KEY_LAPSED, None)


def _settle_moved_scopes(state: dict[str, Any]) -> None:
    """Make *state* a record this build wrote: no retired key, each moved scope as read.

    Called by every writer right after its read. Removing the retired keys alone would
    make a stale ``True`` under a new key count, and so would a new address beside a grant
    given for another, so while either holds both new keys are first set to ``False``,
    which is what they read as. What the retired keys
    said about a lapsed grant is kept for the card (:data:`STATE_KEY_LAPSED`).
    """
    if _moved_scopes_stand(state):
        return
    _keep_lapsed(state, list(lapsed_scopes(state)))
    for key in (STATE_KEY_MEMORY_TEXT, STATE_KEY_NUDGE_EVIDENCE):
        state[key] = False
    for key in RETIRED_STATE_KEYS:
        state.pop(key, None)


def _drop_grants(state: dict[str, Any]) -> None:
    """Take out every yes and the ceiling, as turning Decisions off does; a no stays.

    For an enabling write that names another address than the recorded one: each was given
    for that address, and the write is a review of the new one's main switch alone. What
    the write itself names is applied after this. :func:`rebind_if_enabled` is the one
    write that carries them, on the owner's own pick of a local model.
    """
    state[STATE_KEY_HISTORY_BUDGET] = 0
    for key in (
        STATE_KEY_TOOL_ARGS,
        STATE_KEY_COMPACTION,
        STATE_KEY_MEMORY_TEXT,
        STATE_KEY_NUDGE_EVIDENCE,
        STATE_KEY_DESKTOP_TEXT,
        STATE_KEY_DESKTOP_APP_TEXT,
    ):
        state[key] = False
    for key in (STATE_KEY_BROWSER, STATE_KEY_BROWSER_IMAGES):
        if state.get(key) is not False:
            state.pop(key, None)


def rebind_if_enabled(endpoint: str) -> bool:
    """Move a STANDING consent to *endpoint*; whether it moved. Filesystem IO.

    The check and the write happen under :data:`_SAVE_LOCK`, the lock every consent
    write holds, so a revoking PUT that lands between a caller's read and this write
    cannot be undone: a keystone found off here stays off and nothing is written.
    Only the address changes; every scope and ceiling keeps the value it reads as
    (:func:`_settle_moved_scopes`).
    Raises :class:`ConsentCorruptError` rather than clobbering a corrupt file.
    """
    target = normalize_endpoint(endpoint)
    if not target:
        raise ValueError("a re-bind needs the endpoint it moves to")
    with _SAVE_LOCK:
        state: dict[str, Any] = dict(read_state_strict())
        if not is_enabled(state):
            return False
        _settle_moved_scopes(state)
        if consented_desktop_app_text(state):
            state[STATE_KEY_DESKTOP_APP_ENDPOINT] = target
        else:
            # A yes that reads as off for this address does not come back at another one.
            state[STATE_KEY_DESKTOP_APP_TEXT] = False
            state.pop(STATE_KEY_DESKTOP_APP_ENDPOINT, None)
        state[STATE_KEY_ENDPOINT] = target
        state[STATE_KEY_GRANTED_ENDPOINT] = target
        rewrite_in_place(consent_path(), json.dumps(state, indent=2) + "\n")
    return True
