"""The refusals local authorization raises to its callers.

Callers import them from :mod:`kiro_crew.dashboard.local_authorization`.
"""

from __future__ import annotations


class AuthError(Exception):
    """A refusal in the OAuth error shape (RFC 6749 section 5.2)."""

    def __init__(self, error: str, description: str, status: int = 400, retry_after: int = 0):
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status
        self.retry_after = retry_after


class UnknownRequest(Exception):
    """The owner answered a grant request that does not exist or has expired."""


class RequestAlreadyAnswered(Exception):
    """The owner answered a grant request that already has an answer."""


class ScopesNotRequested(Exception):
    """The owner approved scopes that are empty or not a subset of what the app asked."""


class EntitlementsNotRequested(Exception):
    """The owner gave an entitlement the app did not ask for, or one twice."""


class ScopeNeedsEntitlement(Exception):
    """The owner gave a scope without the entitlement it needs; the message names both."""


class EntitlementsNotHeld(Exception):
    """The owner's new entitlement list for a grant names one the grant does not hold."""


class MemorySettingUnknown(Exception):
    """The owner named a memory setting that is not one of
    ``local_authorization.MEMORY_SETTINGS``."""


class MemoryGlobalNotGiven(Exception):
    """The owner turned on the Global memory switch without giving the entitlement
    ``local_authorization.MEMORY_GLOBAL`` and the scope ``memory:read`` in the same
    decision."""


class BotsNotRequested(Exception):
    """The owner gave Bots that are not a subset of what the app asked, or one twice."""


class BotsNotHeld(Exception):
    """The owner's new Bot list for a grant names a Bot the grant does not hold."""


class InstalledGrantField(Exception):
    """The owner changed the Bots or entitlements of an installed App's grant, which
    follow the App's own page."""


class RemoteGrantField(Exception):
    """The owner changed the Bots, entitlements or work folders of an ``owner_remote``
    grant, which holds none: it reaches every Bot its scopes let it."""


class RootsNotRequested(Exception):
    """The owner gave work folders the app did not ask for, or one twice."""


class RootsNotHeld(Exception):
    """An update names a work folder the grant does not hold."""


class PausedByAppOff(Exception):
    """The owner resumed an installed App's grant that is paused because the App is off."""
