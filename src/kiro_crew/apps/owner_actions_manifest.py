"""The manifest's ``ownerActions`` block: the owner actions an app's tools may ask for.

::

    "ownerActions": {
      "kinds": ["host.attach", "main.pull_build"],
      "own": [
        {
          "name": "main.pull_build",
          "verb": "build",
          "object": "main in its checkout",
          "risk": "low",
          "route": "/owner-actions/pull-build",
          "args": ["checkout"],
          "facts": ["checkout", "restarts"]
        }
      ]
    }

``kinds`` lists every owner action the app's tools may ask for: core's own kinds
(``host.attach`` and the rest, :data:`CORE_KINDS`) and the app's own. ``own`` declares
each kind the app performs itself; its name must be in ``kinds`` and must not be one of
core's, or start with one of core's prefixes (:data:`CORE_PREFIXES`).

An app kind's fields:

* ``verb``: one of :data:`VERBS`. Core words the card's sentence from it:
  ``<App> asks to <verb words> <object>``;
* ``object``: what the verb acts on, at most 60 printable characters, fixed by the
  manifest (never by a tool call);
* ``risk``: ``low`` or ``high``, how much is at stake. The install card shows it; it is
  disclosure only, as "Trust all tools" and a live YOLO answer either;
* ``route``: the app's own route core calls as the owner, ``POST`` with
  ``{"owner_action": {"phase": "check"|"perform", ...}}``;
* ``args``: the argument names a tool may pass (at most 10);
* ``facts``: the fact names the route's check phase returns and the card shows (at most
  10). A fact is a string, or a list of strings the card shows as at most 20 names and a
  count.

No argument or fact is named like a secret (``owner_actions_sdk.SECRET_NAMES``): the owner
types a secret into core's own field.

Each declared kind is one grant entry of the ``ownerActions`` family,
``<kind>@<digest>`` (:func:`grant_entries`): installing approves the entries its card
listed and the owner's click sent back (:func:`card_consent`, :func:`approved_kinds_on_install`),
an install with no card (the CLI, a folder, a registration) approves none, and an update that adds a kind or changes an app kind's declaration holds that
entry back until the owner approves it on the app's page.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.apps.owner_actions_sdk import SECRET_NAMES

MANIFEST_KEY = "ownerActions"
GRANT_FAMILY = "ownerActions"

#: The verbs an app kind may use, and the words core puts in the card's sentence.
VERBS: dict[str, str] = {
    "choose": "choose",
    "allow": "allow",
    "discard": "discard",
    "build": "pull and build",
    "start": "start",
    "stop": "stop",
    "change": "change",
    "register": "register",
}
RISKS = ("low", "high")

#: Core's own kinds; an app may list them in ``kinds`` and never declare them in ``own``.
CORE_KINDS = frozenset(
    {
        "host.attach",
        "host.check",
        "host.detach",
        "host.forget",
        "host.sign_in_code",
        "host.attached_for_others",
        "pod_sign_in.set_mode",
        "pod_sign_in.set_key",
        "pod_sign_in.remove_key",
        "gateway.restart",
        "gateway.cutover",
    }
)
#: Namespaces only core declares kinds in.
CORE_PREFIXES = ("host.", "pod_sign_in.", "gateway.", "owner.")

KIND_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+\Z")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}\Z")
_ROUTE_RE = re.compile(r"^/[A-Za-z0-9_\-/.]{1,199}\Z")
MAX_KINDS = 32
MAX_NAMES = 10
MAX_OBJECT = 60
DIGEST_CHARS = 64


@dataclass(frozen=True)
class AppKind:
    """One kind an app performs itself."""

    name: str
    verb: str
    object: str
    risk: str
    route: str
    args: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()

    def declaration(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "verb": self.verb,
            "object": self.object,
            "risk": self.risk,
            "route": self.route,
            "args": list(self.args),
            "facts": list(self.facts),
        }


@dataclass(frozen=True)
class OwnerActionsBlock:
    kinds: tuple[str, ...] = ()
    own: tuple[AppKind, ...] = ()
    errors: tuple[str, ...] = field(default=())

    def app_kind(self, name: str) -> AppKind | None:
        return next((k for k in self.own if k.name == name), None)


def is_core_kind(name: str) -> bool:
    return name in CORE_KINDS or name.startswith(CORE_PREFIXES)


def _names(where: str, raw: Any, errors: list[str]) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_NAMES:
        errors.append(f"{where} must be a list of at most {MAX_NAMES} names")
        return ()
    out = []
    for item in raw:
        if not isinstance(item, str) or not _NAME_RE.match(item):
            errors.append(f"{where}: {item!r} is not a name")
            continue
        if item.lower() in SECRET_NAMES:
            # The owner types a secret into core's own field; no argument or fact holds one.
            errors.append(f"{where}: {item!r} names a secret")
            continue
        if item not in out:
            out.append(item)
    return tuple(out)


def _app_kind(where: str, raw: Any, errors: list[str]) -> AppKind | None:
    if not isinstance(raw, dict):
        errors.append(f"{where} must be an object")
        return None
    extra = sorted(set(raw) - {"name", "verb", "object", "risk", "route", "args", "facts"})
    if extra:
        errors.append(f"{where}: unknown field {extra[0]!r}")
    name, verb, obj = raw.get("name"), raw.get("verb"), raw.get("object")
    risk, route = raw.get("risk"), raw.get("route")
    ok = True
    if not isinstance(name, str) or not KIND_RE.match(name) or len(name) > 64:
        errors.append(f"{where}.name must be an owner action id such as 'main.pull_build'")
        ok = False
    elif is_core_kind(name):
        errors.append(f"{where}.name {name!r} is one of core's kinds; an app cannot declare it")
        ok = False
    # A list or an object is unhashable: test the type before the lookup.
    if not isinstance(verb, str) or verb not in VERBS:
        errors.append(f"{where}.verb must be one of {', '.join(sorted(VERBS))}")
        ok = False
    if (
        not isinstance(obj, str)
        or not obj.strip()
        or len(obj) > MAX_OBJECT
        or not obj.isprintable()
    ):
        errors.append(f"{where}.object must be 1 to {MAX_OBJECT} printable characters")
        ok = False
    if risk not in RISKS:
        errors.append(f"{where}.risk must be 'low' or 'high'")
        ok = False
    if not isinstance(route, str) or not _ROUTE_RE.match(route) or ".." in route:
        errors.append(
            f"{where}.route must be one of the app's own paths, such as '/owner-actions/x'"
        )
        ok = False
    before = len(errors)
    args = _names(f"{where}.args", raw.get("args"), errors)
    facts = _names(f"{where}.facts", raw.get("facts"), errors)
    if not ok or len(errors) > before:
        return None
    return AppKind(
        str(name), str(verb), " ".join(str(obj).split()), str(risk), str(route), args, facts
    )


def parse(raw: Any) -> OwnerActionsBlock:
    """The block as declared, with every error; an invalid entry is left out."""
    if raw is None:
        return OwnerActionsBlock()
    errors: list[str] = []
    if not isinstance(raw, dict):
        return OwnerActionsBlock(errors=(f"{MANIFEST_KEY} must be an object",))
    extra = sorted(set(raw) - {"kinds", "own"})
    if extra:
        errors.append(f"{MANIFEST_KEY}: unknown field {extra[0]!r}")
    kinds_raw = raw.get("kinds", [])
    kinds: list[str] = []
    if not isinstance(kinds_raw, list) or len(kinds_raw) > MAX_KINDS:
        errors.append(f"{MANIFEST_KEY}.kinds must be a list of at most {MAX_KINDS} kinds")
        kinds_raw = []
    for item in kinds_raw:
        if not isinstance(item, str) or not KIND_RE.match(item) or len(item) > 64:
            errors.append(f"{MANIFEST_KEY}.kinds: {item!r} is not an owner action id")
        elif item not in kinds:
            kinds.append(item)
    own: list[AppKind] = []
    own_raw = raw.get("own", [])
    if not isinstance(own_raw, list) or len(own_raw) > MAX_KINDS:
        errors.append(f"{MANIFEST_KEY}.own must be a list of at most {MAX_KINDS} kinds")
        own_raw = []
    for i, item in enumerate(own_raw):
        decl = _app_kind(f"{MANIFEST_KEY}.own[{i}]", item, errors)
        if decl is None:
            continue
        if decl.name not in kinds:
            errors.append(f"{MANIFEST_KEY}.own[{i}].name {decl.name!r} must also be in kinds")
            continue
        if any(k.name == decl.name for k in own):
            errors.append(f"{MANIFEST_KEY}.own[{i}].name {decl.name!r} is declared twice")
            continue
        own.append(decl)
    for name in kinds:
        if not is_core_kind(name) and not any(k.name == name for k in own):
            errors.append(f"{MANIFEST_KEY}.kinds: {name!r} is neither core's nor declared in own")
    usable = tuple(k for k in kinds if is_core_kind(k) or any(o.name == k for o in own))
    return OwnerActionsBlock(kinds=usable, own=tuple(own), errors=tuple(errors))


def block_of(manifest: Any) -> OwnerActionsBlock:
    """The block of a parsed manifest (its ``extra``) or a raw manifest dict."""
    if isinstance(manifest, dict):
        return parse(manifest.get(MANIFEST_KEY))
    extra = getattr(manifest, "extra", None)
    return parse(extra.get(MANIFEST_KEY) if isinstance(extra, dict) else None)


def entry(name: str, decl: AppKind | None) -> str:
    """The grant entry of kind *name*: ``<kind>@<digest>`` over its declaration."""
    fields: dict[str, Any] = {"name": name}
    if decl is not None:
        fields = decl.declaration()
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{name}@{digest[:DIGEST_CHARS]}"


def grant_entries(manifest: Any) -> dict[str, list[str]]:
    """The :data:`GRANT_FAMILY` entries a manifest declares, one per usable kind."""
    block = block_of(manifest)
    return {GRANT_FAMILY: [entry(k, block.app_kind(k)) for k in block.kinds]}


def disclosed(manifest: Any) -> list[dict[str, Any]]:
    """What an install card lists for each kind: its name, who does it, its class."""
    from kiro_crew.owner_actions.modes import risk_of

    block = block_of(manifest)
    rows = []
    for name in block.kinds:
        decl = block.app_kind(name)
        if decl is not None:
            rows.append(
                {
                    "kind": name,
                    "performer": "app",
                    "words": f"{VERBS[decl.verb]} {decl.object}",
                    "risk": decl.risk,
                    "entry": entry(name, decl),
                }
            )
        else:
            rows.append(
                {
                    "kind": name,
                    "performer": "core",
                    "words": "",
                    # A core kind's class with no arguments: the base case (a detach
                    # without its clean, a switch that is not the first lend).
                    "risk": risk_of(name, {}, {}),
                    "entry": entry(name, None),
                }
            )
    return rows


def owner_actions_grant_row(name: str, manifest: Any) -> dict[str, Any]:
    """The ``ownerActionsGrant`` key of an app row, absent when nothing is declared.

    ``approved`` and ``staged`` hold :func:`disclosed` rows: the kinds the owner's set
    holds, and the ones an install did not approve or an update added or changed, which
    the app's page offers for approval.
    """
    rows = disclosed(manifest)
    if not rows:
        return {}
    # Deferred: the facade's family imports ``point_grants``, which reaches this module.
    from kiro_crew.apps.manager import staged_app_grants  # noqa: PLC0415

    entries = [r["entry"] for r in rows]
    held = set(staged_app_grants(name, GRANT_FAMILY, lambda: entries))
    return {
        "ownerActionsGrant": {
            "approved": [r for r in rows if r["entry"] in held],
            "staged": [r for r in rows if r["entry"] not in held],
        }
    }


def card_consent(sent: object) -> list[str]:
    """The :data:`GRANT_FAMILY` entries a trust card listed and the owner's click sent back
    (*sent*, the install request's ``grantsConsent``)."""
    named = sent.get(GRANT_FAMILY) if isinstance(sent, dict) else None
    return [e for e in named if isinstance(e, str)] if isinstance(named, list) else []


def approved_kinds_on_install(declared: Any, consent: Any) -> list[str]:
    """The :data:`GRANT_FAMILY` entries a fresh install approves: those the manifest it
    installs declares (*declared*, its grant entries) that its card listed (*consent*,
    :func:`card_consent`). An entry binds its kind's declaration, so a kind the card did
    not show, or showed declared another way, waits for the owner on the app's page."""
    listed = declared.get(GRANT_FAMILY) if isinstance(declared, dict) else None
    shown = (
        {e for e in consent if isinstance(e, str)} if isinstance(consent, (list, tuple)) else set()
    )
    return [e for e in listed if e in shown] if isinstance(listed, list) else []


def approved_kinds(name: str) -> frozenset[str]:
    """The kinds app *name* declares and the owner approved, enabled or not. Blocking."""
    from kiro_crew.apps.manager import get_app_manifest, staged_app_grants  # noqa: PLC0415

    manifest = get_app_manifest(name)
    if manifest is None:
        return frozenset()
    entries = grant_entries(manifest)[GRANT_FAMILY]
    held = staged_app_grants(name, GRANT_FAMILY, lambda: entries)
    return frozenset(e.partition("@")[0] for e in held if e in entries)


__all__ = [
    "AppKind",
    "CORE_KINDS",
    "CORE_PREFIXES",
    "GRANT_FAMILY",
    "MANIFEST_KEY",
    "OwnerActionsBlock",
    "RISKS",
    "VERBS",
    "approved_kinds",
    "approved_kinds_on_install",
    "block_of",
    "card_consent",
    "disclosed",
    "entry",
    "grant_entries",
    "is_core_kind",
    "owner_actions_grant_row",
    "parse",
]
