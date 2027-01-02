"""The sign-ins :class:`kiro_crew.auth.service.KasLoginService` is waiting on, one record each.

``auth.service`` owns the table and every change to it; it imports each name back.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from kiro_crew.auth.login import builder_id, control_plane, device, external_idp
from kiro_crew.auth.login.profile_listing import ProfileListed
from kiro_crew.auth.store import KasToken, SocialProvider


@dataclass
class _PendingLogin:
    """A social device authorization awaiting user approval, keyed by login_id."""

    auth: device.DeviceAuthorization
    provider: SocialProvider
    # Consecutive polls that never reached the issuer. Lives on the entry so it
    # disappears with the login itself, and so two flows cannot share a budget.
    transport_failures: int = 0


@dataclass
class _PendingOidcLogin:
    """A device authorization (Builder ID, IdC or a Work account) awaiting approval.

    Carries the dynamically-registered client because the token poll needs its
    credentials (a Work account's identity provider in its place), and the identity/provider pair because they decide both the store
    entry and KAS's governance classification. ``resolve_profile`` marks the IdC
    path, whose token is unusable until a profile ARN is attached. ``held_token`` is
    set when that path lists several profiles: the approved token then waits here,
    with the ``profiles`` offered, until a poll picks one or ``choice_deadline``
    passes.
    """

    client: builder_id.RegisteredClient | external_idp.ExternalIdpMetadata
    auth: builder_id.DeviceAuthorization
    region: str
    identity: str
    provider: str
    resolve_profile: bool
    # The start URL the authorization was begun against, recorded on the stored
    # token (``KasToken.extra["start_url"]``) so a later ``whoami`` can say WHICH
    # organisation an Identity Center sign-in belongs to. Configuration, not a
    # credential.
    start_url: str = ""
    # Same budget as _PendingLogin.transport_failures, for the SSO-OIDC poll.
    transport_failures: int = 0
    # True while one poll of this login is between the token call and its answer.
    # That poll may have redeemed the device code and be waiting on the profile
    # lookup; a second poll then would present the spent code, be refused, and
    # drop the login under the first.
    polling: bool = False
    # Out of the repr: KasToken's own repr prints the token.
    held_token: KasToken | None = field(default=None, repr=False)
    profiles: list[control_plane.KiroProfile] = field(default_factory=list)
    selected: str = ""
    choice_deadline: datetime | None = None
    # The store's sign-in generation when ``held_token`` was approved. The pick
    # saves only while it is unchanged, so a sign-in that finished during the wait
    # is not overwritten by this older approval.
    signin_gen: str = ""
    # Listed profiles left out of ``profiles`` (:func:`usable_profiles`).
    hidden: int = 0
    # A Work account's provider is not asked again before this (its own interval).
    next_poll: float = 0.0


@dataclass
class _PendingProfileChoice:
    """A stored company sign-in offered its Kiro profiles again, waiting for a pick.

    No device code exists: the profiles were listed with the stored sign-in's own
    token. ``signin_gen`` is the store's sign-in generation at that read; a pick is
    stored only while it still is (``_save_token``).
    """

    # Out of the repr: KasToken's own repr prints the token.
    held_token: KasToken = field(repr=False)
    profiles: list[control_plane.KiroProfile]
    selected: str
    choice_deadline: datetime
    signin_gen: str
    hidden: int = 0


@dataclass
class _PendingLoopbackLogin:
    """A loopback (PKCE) social login whose listener task is running in-process.

    ``task`` owns the bound callback port until it resolves: it serves the redirect
    and exchanges the code. Polling only inspects the task; cancelling it is what
    releases the port early. After a sign-in the listener alone stays, answering a
    later tab until the attempt's deadline or the next sign-in.
    """

    # Answers the token and the store's sign-in generation read as it was approved: the
    # poll that saves it can come much later (a hidden tab), after a newer sign-in.
    task: asyncio.Task[tuple[KasToken, str]]
    # The social provider the user clicked, or None for the AWS sign-ins and for the
    # organization (external IdP) sign-in, whose failure does not fall back to a code.
    provider: SocialProvider | None
    expires_at: datetime
    # A company or organization sign-in's listing, filled by its task when it lists several
    # profiles (the token then carries none). The poll that finds the task done
    # holds its token here, as ``_PendingOidcLogin`` does, until a pick or
    # ``choice_deadline``.
    listed: ProfileListed | None = None
    # The AWS sign-in the person picked on the Kiro page, filled by the task (_aws_choice).
    aws_choice: dict[str, Any] = field(default_factory=dict, repr=False)
    held_token: KasToken | None = field(default=None, repr=False)
    profiles: list[control_plane.KiroProfile] = field(default_factory=list)
    selected: str = ""
    choice_deadline: datetime | None = None
    signin_gen: str = ""
    # Always 0: a browser sign-in is never filtered.
    hidden: int = 0


_PendingKind = _PendingLogin | _PendingOidcLogin | _PendingLoopbackLogin | _PendingProfileChoice


def _expires_at(entry: _PendingKind) -> datetime:
    if isinstance(entry, _PendingLoopbackLogin):
        listed = entry.listed.choice_deadline if entry.listed else None
        return entry.choice_deadline or listed or entry.expires_at
    if isinstance(entry, _PendingProfileChoice):
        return entry.choice_deadline
    if isinstance(entry, _PendingOidcLogin) and entry.choice_deadline is not None:
        return entry.choice_deadline
    return entry.auth.expires_at


def _poll_in_flight(entry: _PendingKind) -> bool:
    """Whether a poll of this SSO-OIDC login is running (``_PendingOidcLogin.polling``).

    Such a login is neither polled again nor dropped as expired: the poll owns it
    until it answers.
    """
    return isinstance(entry, _PendingOidcLogin) and entry.polling


def _release(entry: _PendingKind) -> None:
    """Drop an entry's live resources; only a loopback login holds any (its port)."""
    if isinstance(entry, _PendingLoopbackLogin) and not entry.task.done():
        entry.task.cancel()


async def _release_and_wait(entries: list[_PendingKind]) -> None:
    """Release each entry, then wait until its listener task has unwound.

    Cancelling only asks the listener to stop; its socket closes when the task
    runs its cleanup. Waiting here means the port is free once the caller returns.
    """
    for entry in entries:
        _release(entry)
    tasks = [entry.task for entry in entries if isinstance(entry, _PendingLoopbackLogin)]
    if tasks:
        await asyncio.wait(tasks)
