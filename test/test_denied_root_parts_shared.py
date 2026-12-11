"""Pins the credential dot-dir denylist to ONE shared owner.

Apps that screen operator-picked paths against a set of credential dot-dirs that
the `is_sensitive_path()` floor does not enumerate consume
:data:`kiro_crew.security.DENIED_ROOT_PARTS`, the SAME object — identity, not
equality — so a credential directory added for one app can never silently miss
another. Each consumer pins its own identity, in its own tests where it has them;
an app backend reads it as `kiro_crew.apps.backend_sdk.DENIED_ROOT_PARTS`, whose
identity `test_app_backend_sdk_content.py` pins.
"""

from __future__ import annotations

from kiro_crew.security import DENIED_ROOT_PARTS


class TestDeniedRootPartsSharedOwner:
    def test_owner_is_an_immutable_frozenset_of_dot_dirs(self):
        # The guard's semantics depend on immutability (no consumer can mutate
        # the shared set) and on every entry being a dot-dir path *part*.
        assert isinstance(DENIED_ROOT_PARTS, frozenset)
        assert DENIED_ROOT_PARTS  # never empty — an empty set silently disables the guard
        for part in DENIED_ROOT_PARTS:
            assert part.startswith("."), part
            assert "/" not in part and "\\" not in part, part
