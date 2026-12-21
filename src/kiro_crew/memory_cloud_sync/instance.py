"""Which Crew instance this data home is, for the cloud.

One data home is one instance. Its id is minted once, the first time a round runs,
and kept in ``instance.json`` beside the sync state; its name is the host's name
until the owner changes it. The id names the instance's cloud namespace
(:func:`.records.namespace_for_instance`), so it never changes: a file that is there
and cannot be read is an error, never a reason to mint a second id, which would
start a second copy of this instance's memory in the account.

The one record that is replaced is a registration that never finished
(:func:`begin_again`): the service confirmed no owner for it, so no memory was sent
under its id, and the sign-in that began it is not the one signed in.
"""

from __future__ import annotations

import json
import re
import secrets
import socket
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from kiro_crew.memory_cloud_sync.cloud import KIND_ACCOUNT_UNVERIFIED, CloudError
from kiro_crew.memory_cloud_sync.records import (
    INSTANCE_NAMESPACE_PREFIX,
    is_instance_id,
    is_owner_binding,
)

INSTANCE_FILE = "instance.json"
STATUS_FILE = "status.json"
_CLAIM_FILE = "upload.claim"
MAX_NAME_CHARS = 200


@dataclass(frozen=True)
class Instance:
    """This data home's identity in the cloud."""

    id: str
    name: str
    created_at: float
    # Only an unfinished registration keeps the sign-in that began it: its generation
    # and its identity pin (:func:`.cloud.identity_pin`), which holds nothing of the
    # access token, so a renewed token of that sign-in can finish the registration.
    # A restored home starts with a verified source, and has no registration login yet.
    first_sign_in: str | None = None
    credential_pin: str | None = None
    owner_binding: str | None = None
    source_id: str | None = None

    def pin_first_login(self, directory: Path, credential_pin: str, sign_in: str) -> Instance:
        """Remember which sign-in may retry the new restored registration after a crash."""
        return _save(directory, replace(self, first_sign_in=sign_in, credential_pin=credential_pin))

    def record_source(self, directory: Path, source_id: str, owner_binding: str) -> Instance:
        """Bind this registered home to the source a one-time load came from.

        Only a home whose own registration the server confirmed for the same owner:
        the next round verifies the source's owner before it sends anything, as it
        does for a restored home.
        """
        if (
            not is_instance_id(source_id)
            or source_id == self.id
            or not is_owner_binding(owner_binding)
            or self.owner_binding != owner_binding
            or self.first_sign_in is not None
            or self.credential_pin is not None
        ):
            raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
        return _save(directory, replace(self, source_id=source_id))

    def confirm_owner(self, directory: Path, binding: str) -> None:
        """Compare before releasing any items; promote a pending registration durably."""
        if not is_owner_binding(binding) or self.owner_binding not in (None, binding):
            raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
        if self.first_sign_in is not None:
            _save(
                directory,
                replace(
                    self,
                    owner_binding=binding,
                    first_sign_in=None,
                    credential_pin=None,
                    source_id=None,
                ),
            )


def _host_name() -> str:
    try:
        name = socket.gethostname()
    except OSError:
        name = ""
    return (name or "Kiro Crew")[:MAX_NAME_CHARS]


def load_or_create(directory: Path, *, credential_pin: str, sign_in: str) -> Instance:
    """The instance recorded in *directory*, minted on the first call.

    *credential_pin* is the round's sign-in identity (:func:`.cloud.identity_pin`).
    Another identity on a home with no server proof raises ``CloudError``; a renewed
    token of the same sign-in is the same identity. A malformed instance raises
    ``ValueError``. Neither path creates a new instance; a round asks
    :func:`begin_again` first, which replaces a registration that never finished.
    """
    if not re.fullmatch(r"[0-9a-f]{64}", credential_pin) or not sign_in:
        raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
    found = _read(directory, credential_pin)
    if found is None:
        return _create(directory, first_sign_in=sign_in, credential_pin=credential_pin)
    return found


def begin_again(
    directory: Path, *, credential_pin: str, sign_in: str, forget: Callable[[], None]
) -> Instance | None:
    """Replace a registration that never finished and that another sign-in began.

    The pin protects an instance that has an owner. A record with no owner binding was
    never confirmed by the service, and a round sends items only after that, so nothing
    was uploaded under its id. When the round's sign-in is not the one that began it (a
    sign-out and sign-in, the same person's included, or another identity), that record
    is discarded and a registration with a new id begins under the round's sign-in: the
    old id is never reused, and never finished under another identity.

    Returns ``None`` when there is nothing to replace: no record, an owner, or the
    sign-in that began it. A record with no owner and no pin (it names no sign-in to
    compare) and one beside a namespace's sync state (an item pass ran) stay refused by
    :func:`load_or_create`. *forget* runs before the record is replaced and durably
    drops what the caller keeps about the discarded id, so a crash between the two
    leaves either the old record (replaced on the next round) or the new one with
    nothing of the old.
    """
    if not re.fullmatch(r"[0-9a-f]{64}", credential_pin) or not sign_in:
        raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
    found = _read(directory, None)
    if (
        found is None
        or found.owner_binding is not None
        or found.first_sign_in is None
        or found.credential_pin == credential_pin
        or any(directory.glob(f"{INSTANCE_NAMESPACE_PREFIX}*.json"))
    ):
        return None
    forget()
    new_id = secrets.token_hex(16)
    while new_id == found.id:
        new_id = secrets.token_hex(16)
    return _save(
        directory,
        Instance(
            new_id, found.name, time.time(), first_sign_in=sign_in, credential_pin=credential_pin
        ),
    )


def recorded(directory: Path) -> Instance | None:
    """The instance recorded in *directory*, or None when no round has minted one.

    Never mints. Raises as :func:`load_or_create` does for a record that cannot be
    read or is malformed; which login may continue an unconfirmed registration is
    that function's check, not this read's.
    """
    return _read(directory, None)


def _read(directory: Path, credential_pin: str | None) -> Instance | None:
    path = directory / INSTANCE_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        from kiro_crew.memory_generation import memory_home

        if memory_home(directory.parent) != directory.parent:
            raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED) from None
        return None
    except OSError as exc:
        raise ValueError(f"the instance record could not be read ({type(exc).__name__})") from None
    try:
        raw = json.loads(text)
    except ValueError:
        raise ValueError("the instance record is not JSON") from None
    if not isinstance(raw, dict) or not is_instance_id(raw.get("id")):
        raise ValueError("the instance record names no instance id")
    first_sign_in, pin = raw.get("first_sign_in"), raw.get("credential_pin")
    owner, source = raw.get("owner_binding"), raw.get("source_id")
    if (
        ("owner_binding" in raw and not is_owner_binding(owner))
        or ("source_id" in raw and (not is_instance_id(source) or source == raw["id"] or not owner))
        or (owner is not None and source is None and pin is not None)
        or ((first_sign_in is None) != (pin is None))
        or (
            pin is not None and (not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin))
        )
        or (first_sign_in is not None and (not isinstance(first_sign_in, str) or not first_sign_in))
        # Without independent owner proof, only the sign-in identity that began the
        # registration may finish it. The pin is compared, never a token value.
        or (credential_pin is not None and owner is None and pin != credential_pin)
    ):
        raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
    # A dashboard import belongs to an already registered destination. Its
    # source binding travels inside the selected generation; it is effective
    # even when boot died immediately after rename, before any sync could run.
    from kiro_crew.memory_cloud_sync import restore_record
    from kiro_crew.memory_generation import memory_home

    if memory_home(directory.parent) != directory.parent:
        receipt = restore_record.read(directory)
        if (
            receipt.get("destination") != raw["id"]
            or receipt.get("owner") != owner
            or not owner
            or first_sign_in is not None
            or source not in (None, receipt["source_id"])
        ):
            raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
        source = receipt["source_id"]
    name = raw.get("name")
    created = raw.get("created_at")
    return Instance(
        id=raw["id"],
        first_sign_in=first_sign_in,
        credential_pin=pin,
        owner_binding=owner,
        source_id=source,
        name=name[:MAX_NAME_CHARS] if isinstance(name, str) and name.strip() else _host_name(),
        created_at=(
            float(created)
            if isinstance(created, (int, float)) and not isinstance(created, bool)
            else 0.0
        ),
    )


def create_restored(directory: Path, source_id: str, owner_binding: str) -> Instance:
    """Mint a fresh id in staging's sync directory, bound to the verified source. Local only."""
    if not is_instance_id(source_id) or not is_owner_binding(owner_binding):
        raise ValueError("a restored home requires a source id and its verified owner binding")
    return _create(directory, source_id=source_id, owner_binding=owner_binding)


def _save(directory: Path, instance: Instance) -> Instance:
    from kiro_crew.atomic_write import atomic_write, fsync_dir

    body = {k: v for k, v in asdict(instance).items() if v is not None}
    atomic_write(
        directory / INSTANCE_FILE, json.dumps(body, sort_keys=True), fsync=True, mode=0o600
    )
    fsync_dir(directory)
    return instance


def _create(
    directory: Path,
    *,
    first_sign_in: str | None = None,
    credential_pin: str | None = None,
    source_id: str | None = None,
    owner_binding: str | None = None,
) -> Instance:
    from kiro_crew import platform_compat
    from kiro_crew.atomic_write import fsync_dir

    platform_compat.make_owner_only_dir(directory)
    path = directory / INSTANCE_FILE
    if path.exists() or path.is_symlink():
        raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
    # Only the process that claims a new home may mint its id. Keep the claim:
    # a missing instance.json after a crash or partial restore is not a new home.
    try:
        (path.parent / _CLAIM_FILE).touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED) from None
    if any(directory.glob(f"{INSTANCE_NAMESPACE_PREFIX}*.json")):
        raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
    # Old homes did not have a claim. An old status naming an instance is binding
    # evidence even if both its instance file and namespace state were lost.
    try:
        status = json.loads((path.parent / STATUS_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        status = {}
    if not isinstance(status, dict) or any(
        key in status for key in ("instance", "instance_record_at", "instance_record_name")
    ):
        raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
    instance = Instance(
        secrets.token_hex(16),
        _host_name(),
        time.time(),
        first_sign_in=first_sign_in,
        credential_pin=credential_pin,
        source_id=source_id,
        owner_binding=owner_binding,
    )
    if instance.id == instance.source_id:
        raise CloudError("BindUpload", KIND_ACCOUNT_UNVERIFIED)
    _save(directory, instance)
    fsync_dir(directory.parent)
    return instance
