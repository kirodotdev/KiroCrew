"""Settings admins edit in the portal, merged over ``server.json``.

Precedence. ``server.json`` holds what the server needs before anyone can sign
in, and only it: ``public_url``, ``listen``, ``tls``, ``trusted_proxies``
and ``auth.dev_login``. Everything else is a
*section* (:data:`SECTIONS`) the portal edits and the database keeps. Until a
section is first saved in the portal it reads from ``server.json``, so a file an
operator wrote keeps working; once saved, the saved document replaces the
file's value for that section's keys, and the portal says the file also sets
them. Reverting a section (``DELETE``) drops the saved document and the file
applies again. One rule, no field-by-field mixing: a section comes wholly from
one place.

Validation. The effective config is the file's document with each saved
section put in its place, read by the very
:func:`~kiro_crew.kirocrew_server.config.parse_config` that reads the file, so a
save the file reader would refuse is refused with the same message, and the
running server never holds a config ``serve`` would not start on.

Secrets. A field that holds a credential (a section's ``secret_paths``) takes
``{"set": "<the secret>"}``: the value is sealed by
:class:`~kiro_crew.kirocrew_server.secret_box.SecretBox` into the ``vault`` table
under a name derived from where it sits (``sign_in.providers.corp.client_secret``)
and the document keeps only ``vault:<name>``. :class:`StoreVault` opens it at the
moment of use. A secret is write-only: reads show its name and the hint of its last
four characters. A saved document may otherwise hold only a ``vault:`` reference to
the section's own stored secrets, or the very ``env:``/``file:`` reference
``server.json`` sets at that field (:func:`check_references`): an ``env:`` or
``file:`` reference resolves to whatever the server process can read, and the
resolved value goes to a token endpoint the admin chose, so only the operator who writes ``server.json`` names one. A portal
admin is less trusted than that operator, as the bootstrap keys being file-only
already says.

Applying. A save computes the new effective config and hands it to
:meth:`~kiro_crew.kirocrew_server.context.ServerContext.apply_config`, which swaps
``ctx.config`` in one assignment and tells the parts that keep their own copy
(sign-in clients) through ``ctx.config_listeners``.

Never locked out. A save that would leave no active admin able to sign in (no
admin of a configured provider, and no local admin with a password while local
sign-in is on) is refused with ``lockout``.

A new section is one :class:`SettingsSection` row: where its document lives in
the config, which fields are secrets, and the portal element that edits it (the
portal falls back to a JSON editor when it has none).
"""

from __future__ import annotations

import copy
import dataclasses
import threading
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from kiro_crew.kirocrew_server.config import (
    _SECRET_REF_RE,
    VAULT_PREFIX,
    ConfigError,
    ServerConfig,
    Vault,
    parse_config,
)
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.secret_box import SecretBox, SecretBoxError
from kiro_crew.kirocrew_server.store import Store
from kiro_crew.kirocrew_server.store_accounts import LOCAL_PROVIDER

EXTRA_KEY = "settings"
SECRET_SET_KEY = "set"
_HINT_MIN_CHARS = 12


@dataclass(frozen=True)
class SettingsSection:
    """One settings section: a document the portal edits as a whole."""

    id: str
    #: The ``server.json`` key the document lives under; empty for a section of
    #: records rather than config (local accounts).
    root: str = ""
    #: The keys of ``root`` the section owns; empty when it owns the whole object.
    keys: tuple[str, ...] = ()
    #: Where credentials sit, as paths; ``*`` is every item of a list (named by
    #: its ``id``) or every key of an object.
    secret_paths: tuple[tuple[str, ...], ...] = ()

    @property
    def is_config(self) -> bool:
        return bool(self.root)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "config" if self.is_config else "records",
            "secret_paths": [".".join(p) for p in self.secret_paths],
        }


SECTIONS: tuple[SettingsSection, ...] = (
    SettingsSection(
        "sign_in",
        root="auth",
        keys=("providers", "admins", "session_hours", "local_login"),
        secret_paths=(("providers", "*", "client_secret"),),
    ),
    SettingsSection("users"),
)
SECTIONS_BY_ID = {s.id: s for s in SECTIONS}


class SettingsError(Exception):
    """A save the server refuses; ``code`` is the API's error code."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


# -- documents ---------------------------------------------------------------------------


def file_document(section: SettingsSection, source: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """What ``server.json`` sets for ``section``; ``None`` when it sets nothing."""
    value = source.get(section.root)
    if not isinstance(value, dict):
        return None
    if not section.keys:
        return copy.deepcopy(value) if value else None
    doc = {k: copy.deepcopy(value[k]) for k in section.keys if k in value}
    return doc or None


def merged_raw(source: Mapping[str, Any], saved: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The file's document with each saved section in its place."""
    raw = copy.deepcopy(dict(source))
    for section in SECTIONS:
        doc = saved.get(section.id)
        if not section.is_config or doc is None:
            continue
        if section.keys:
            base = raw.get(section.root)
            merged = {k: v for k, v in (base if isinstance(base, dict) else {}).items()}
            for key in section.keys:
                merged.pop(key, None)
            merged.update(copy.deepcopy(dict(doc)))
            raw[section.root] = merged
        else:
            raw[section.root] = copy.deepcopy(dict(doc))
    return raw


def _walk(
    value: Any, path: tuple[str, ...], names: tuple[str, ...]
) -> list[tuple[Any, Any, tuple[str, ...]]]:
    """``(container, key, name parts)`` for every slot ``path`` reaches in ``value``."""
    if not path:
        return []
    head, rest = path[0], path[1:]
    slots: list[tuple[Any, Any, tuple[str, ...]]] = []
    if head == "*":
        if isinstance(value, list):
            items = [
                (i, str(v.get("id") or i) if isinstance(v, dict) else str(i))
                for i, v in enumerate(value)
            ]
        elif isinstance(value, dict):
            items = [(k, str(k)) for k in value]
        else:
            return []
        for key, label in items:
            if rest:
                slots += _walk(value[key], rest, names + (label,))
            else:
                slots.append((value, key, names + (label,)))
        return slots
    if not isinstance(value, dict) or head not in value:
        return []
    if not rest:
        return [(value, head, names + (head,))]
    return _walk(value[head], rest, names + (head,))


def secret_slots(section: SettingsSection, doc: Any) -> list[tuple[Any, Any, str]]:
    """``(container, key, vault name)`` for every secret field present in ``doc``."""
    out = []
    for path in section.secret_paths:
        for container, key, parts in _walk(doc, path, ()):
            out.append((container, key, ".".join((section.id,) + parts)))
    return out


def vault_names(section: SettingsSection, doc: Any) -> set[str]:
    """The stored secrets ``doc`` refers to."""
    names = set()
    for container, key, _name in secret_slots(section, doc):
        value = container[key]
        if isinstance(value, str) and value.startswith(VAULT_PREFIX):
            names.add(value[len(VAULT_PREFIX) :])
    return names


def check_references(
    section: SettingsSection, doc: Any, file_doc: Optional[Mapping[str, Any]]
) -> None:
    """Refuse a reference a portal save may not make; see the module docstring.

    Run after :func:`take_new_secrets`, so every secret typed in is already a
    reference to the section's own vault.
    """
    from_file = {
        name: container[key]
        for container, key, name in secret_slots(section, file_doc or {})
        if isinstance(container[key], str)
    }
    own = section.id + "."
    for container, key, name in secret_slots(section, doc):
        value = container[key]
        if not isinstance(value, str) or not _SECRET_REF_RE.fullmatch(value.strip()):
            continue
        reference = value.strip()
        if reference.startswith(VAULT_PREFIX):
            if reference[len(VAULT_PREFIX) :].startswith(own):
                continue
            raise SettingsError(
                "secret_reference", f"{name} may name only a secret stored in {section.id}"
            )
        if from_file.get(name, "").strip() == reference:
            continue
        raise SettingsError(
            "secret_reference",
            f"{name}: env: and file: references are set in server.json only; paste the"
            " secret itself to store it",
        )


def take_new_secrets(section: SettingsSection, doc: dict[str, Any]) -> dict[str, str]:
    """Replace each ``{"set": value}`` in ``doc`` with its vault reference; the values."""
    found: dict[str, str] = {}
    for container, key, name in secret_slots(section, doc):
        value = container[key]
        if isinstance(value, dict) and set(value) == {SECRET_SET_KEY}:
            plain = value[SECRET_SET_KEY]
            if not isinstance(plain, str) or not plain.strip():
                raise SettingsError("invalid_request", f"{name} needs a value to store")
            found[name] = plain.strip()
            container[key] = VAULT_PREFIX + name
    return found


def secret_hint(plain: str) -> str:
    """The last four characters, for telling two stored values apart; never more."""
    return plain[-4:] if len(plain) >= _HINT_MIN_CHARS else ""


# -- the vault ---------------------------------------------------------------------------


class StoreVault:
    """:class:`~kiro_crew.kirocrew_server.config.Vault` over the ``vault`` table."""

    def __init__(self, store: Store, box: SecretBox) -> None:
        self._store = store
        self._box = box

    def __repr__(self) -> str:
        return "<StoreVault>"

    def has(self, name: str) -> bool:
        return self._store.vault_sealed(name) is not None

    def open(self, name: str) -> str:
        sealed = self._store.vault_sealed(name)
        if sealed is None:
            raise ConfigError(f"the stored secret {name!r} does not exist")
        try:
            return self._box.open(sealed, VAULT_PREFIX + name)
        except SecretBoxError as exc:
            raise ConfigError(f"the stored secret {name!r} does not open: {exc}") from None


class _TrialVault:
    """The stored secrets plus the ones a save is about to store: for validating it."""

    def __init__(self, vault: Vault, pending: Mapping[str, str]) -> None:
        self._vault = vault
        self._pending = pending

    def has(self, name: str) -> bool:
        return name in self._pending or self._vault.has(name)

    def open(self, name: str) -> str:
        return self._pending[name] if name in self._pending else self._vault.open(name)


# -- the lockout guard -------------------------------------------------------------------


def an_admin_can_sign_in(store: Store, config: ServerConfig) -> bool:
    """Whether some active admin has a way in under ``config``."""
    from kiro_crew.kirocrew_server.web_auth import DEV_PROVIDER

    for admin in store.active_admins():
        if admin.provider == LOCAL_PROVIDER:
            account = store.local_account(admin.id)
            if config.auth.local_login and account is not None and account.has_password:
                return True
        elif admin.provider == DEV_PROVIDER:
            if config.auth.dev_login:
                return True
        elif config.provider(admin.provider) is not None:
            return True
    return False


# -- the service -------------------------------------------------------------------------


class Settings:
    """The file's config, the saved sections, and saving them; thread-safe."""

    def __init__(self, file_config: ServerConfig, store: Store, box: SecretBox) -> None:
        self.file_config = file_config
        self.store = store
        self.box = box
        self.vault = StoreVault(store, box)
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return "<Settings>"

    @property
    def source(self) -> Mapping[str, Any]:
        return self.file_config.source

    def _parse(self, saved: Mapping[str, Mapping[str, Any]], vault: Vault) -> ServerConfig:
        raw = merged_raw(self.source, saved)
        config = parse_config(raw, self.file_config.home, vault=vault)
        # The merged config remembers the file's own document: the next merge starts there.
        return dataclasses.replace(config, source=self.file_config.source)

    def effective(self) -> ServerConfig:
        """``server.json`` with every saved section; raises :class:`ConfigError`."""
        saved = {k: v.doc for k, v in self.store.saved_sections().items()}
        return self._parse(saved, self.vault)

    def view(self, section_id: str) -> dict[str, Any]:
        """A section as the portal shows it: its document, where it came from, its secrets."""
        section = SECTIONS_BY_ID[section_id]
        saved = self.store.saved_sections().get(section_id)
        from_file = file_document(section, self.source) if section.is_config else None
        if saved is not None:
            doc: Optional[dict[str, Any]] = copy.deepcopy(saved.doc)
            source = "saved"
        elif from_file is not None:
            doc, source = from_file, "file"
        else:
            doc, source = ({} if section.is_config else None), "default"
        entries = self.store.vault_entries()
        secrets = {
            name: entries[name].to_public()
            for name in sorted(vault_names(section, doc))
            if name in entries
        }
        return {
            "definition": section.to_public(),
            "settings": doc,
            "source": source,
            "file_sets": from_file is not None,
            "updated_at": saved.updated_at if saved else None,
            "updated_by": saved.updated_by if saved else None,
            "secrets": secrets,
        }

    def _check_doc(self, section: SettingsSection, doc: Any) -> dict[str, Any]:
        if not section.is_config:
            raise SettingsError("not_found", "No such settings section.", 404)
        if not isinstance(doc, dict):
            raise SettingsError("invalid_request", "settings must be an object")
        if section.keys:
            unknown = sorted(set(doc) - set(section.keys))
            if unknown:
                raise SettingsError(
                    "invalid_request",
                    f"{section.id} settings have unknown keys: {', '.join(unknown)}",
                )
        return copy.deepcopy(doc)

    def save(self, section_id: str, doc: Any, actor: str) -> tuple[ServerConfig, dict[str, Any]]:
        """Validate and store one section; the new effective config and what changed."""
        section = SECTIONS_BY_ID.get(section_id)
        if section is None:
            raise SettingsError("not_found", "No such settings section.", 404)
        doc = self._check_doc(section, doc)
        with self._lock:
            new_secrets = take_new_secrets(section, doc)
            check_references(section, doc, file_document(section, self.source))
            saved = {k: v.doc for k, v in self.store.saved_sections().items()}
            before = saved.get(section_id)
            saved[section_id] = doc
            try:
                trial = self._parse(saved, _TrialVault(self.vault, new_secrets))
            except ConfigError as exc:
                raise SettingsError("invalid_settings", str(exc)) from None
            if not an_admin_can_sign_in(self.store, trial):
                raise SettingsError("lockout", LOCKOUT_MESSAGE, 409)
            keep = vault_names(section, doc)
            stale = tuple(
                name
                for name in self.store.vault_entries()
                if name.startswith(section_id + ".") and name not in keep
            )
            sealed = {
                name: (self.box.seal(plain, VAULT_PREFIX + name), secret_hint(plain))
                for name, plain in new_secrets.items()
            }
            self.store.save_section(section_id, doc, actor, secrets=sealed, drop_secrets=stale)
            config = self.effective()
        before = before or {}
        changed = {k for k in set(doc) | set(before) if before.get(k) != doc.get(k)}
        # A secret stored again keeps its reference text, so name its key too.
        changed |= {name.split(".")[1] for name in new_secrets}
        return config, {"keys": sorted(changed), "secrets_set": sorted(new_secrets)}

    def revert(self, section_id: str) -> ServerConfig:
        """Drop a section's saved document so ``server.json`` applies again."""
        section = SECTIONS_BY_ID.get(section_id)
        if section is None or not section.is_config:
            raise SettingsError("not_found", "No such settings section.", 404)
        with self._lock:
            saved = {k: v.doc for k, v in self.store.saved_sections().items()}
            if saved.pop(section_id, None) is None:
                raise SettingsError("not_saved", "This section has no saved settings.", 409)
            try:
                trial = self._parse(saved, self.vault)
            except ConfigError as exc:
                raise SettingsError("invalid_settings", str(exc)) from None
            if not an_admin_can_sign_in(self.store, trial):
                raise SettingsError("lockout", LOCKOUT_MESSAGE, 409)
            stale = tuple(n for n in self.store.vault_entries() if n.startswith(section_id + "."))
            self.store.forget_section(section_id, stale)
            return self.effective()


LOCKOUT_MESSAGE = (
    "With these settings no administrator could sign in. Keep local sign-in on, or have an"
    " administrator sign in once through the identity provider first."
)


def settings_of(ctx: ServerContext) -> Settings:
    settings: Settings = ctx.extras[EXTRA_KEY]
    return settings


def build(ctx: ServerContext, file_config: ServerConfig) -> ServerConfig:
    """Attach the settings service to ``ctx``; the effective config to run with."""
    settings = Settings(file_config, ctx.store, SecretBox.for_home(file_config.home))
    ctx.extras[EXTRA_KEY] = settings
    return settings.effective()
