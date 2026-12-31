#!/bin/sh
# git runs this through gpg.program to sign and verify; see test/signing_helpers.py.
verify=
for arg in "$@"; do
    [ "$arg" = "--verify" ] && verify=1
done
cat >/dev/null

if [ "$verify" ]; then
    # Under log.showSignature git prints this before the commit; a silent verifier
    # would leave no signature line for a reader to let through.
    echo "No signature" >&2
    exit 1
fi

# In gpg's own status order: git 2.34 finds SIG_CREATED only after a newline.
echo '[GNUPG:] BEGIN_SIGNING H8' >&2
echo '[GNUPG:] SIG_CREATED D 1 8 00 0 FP' >&2
printf -- '-----BEGIN PGP SIGNATURE-----\nZmFrZQ==\n-----END PGP SIGNATURE-----\n'
