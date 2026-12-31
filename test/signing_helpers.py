"""Host-independent OpenPGP config for tests that read signed commits.

The host's signing tool may be missing or unable to sign, and git before 2.34 cannot
sign in SSH format. The readers under test pass ``--no-show-signature`` regardless of
the format, so an OpenPGP stand-in gives the same result on every host and git version.
"""

from pathlib import Path

# Run from the checkout: a temp dir mounted noexec cannot run a program written into it.
_SIGNER = Path(__file__).resolve().parent / "fixtures" / "stand-in-gpg.sh"

STAND_IN_OPENPGP_SIGNING = (
    ("gpg.format", "openpgp"),
    ("gpg.program", str(_SIGNER)),
    ("user.signingKey", "test"),
)
