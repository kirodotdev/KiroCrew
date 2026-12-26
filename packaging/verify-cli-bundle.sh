#!/usr/bin/env bash
# The CLI bundle's release gate: install Crew from the bundle with the network
# off, in a container at the platform wheel's glibc floor.
#
#   packaging/verify-cli-bundle.sh <dir>
#
# <dir> is build-cli-bundle.sh's output: one bundle and the wheel it is for.
# Passes only when the archive is safe to unpack, the install finishes, `pip
# check` is clean, the CLI answers with the wheel's version, the engine is found
# inside the wheel, and a dependency wheel with one byte added is refused.
set -euo pipefail

if [ "${1:-}" != --inside ]; then
  HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  DIR="$(cd "${1:?usage: verify-cli-bundle.sh <dir>}" && pwd)"
  # shellcheck source=packaging/cli-bundle-image.sh
  . "$HERE/cli-bundle-image.sh"
  exec docker run --rm --network none -v "$DIR:/in:ro" -v "$HERE/verify-cli-bundle.sh:/gate.sh:ro" \
    "$BUNDLE_IMAGE" bash /gate.sh --inside
fi

fail() { echo "::error::bundle gate: $*" >&2; exit 1; }

[ "$(ls /sys/class/net)" = lo ] || fail "the container has a network: $(ls /sys/class/net)"
BUNDLES=(/in/kirocrew-bundle-*.tar.gz)
WHEELS=(/in/kirocrew-*.whl)
{ [ "${#BUNDLES[@]}" -eq 1 ] && [ -f "${BUNDLES[0]}" ]; } || fail "expected one bundle"
{ [ "${#WHEELS[@]}" -eq 1 ] && [ -f "${WHEELS[0]}" ]; } || fail "expected one wheel"
WHEEL="${WHEELS[0]}"
VERSION="${WHEEL#/in/kirocrew-}"; VERSION="${VERSION%%-*}"

# What an installer may assume before it unpacks: known top-level names, no
# absolute path, no `..`, only files, directories and links, and every link
# naming a file in its own directory.
tar -tvzf "${BUNDLES[0]}" > /tmp/listing
awk '
  { type = substr($1, 1, 1); name = $6; ok = 1
    if (type !~ /^[-dl]$/) ok = 0
    if (name !~ /^(python|wheels|requirements\.txt|THIRD-PARTY-NOTICES\.txt)(\/|$)/) ok = 0
    if (name !~ /^[A-Za-z0-9._+\/@-]+$/ || name ~ /(^|\/)\.\.(\/|$)/) ok = 0
    if (type == "l") { if (NF != 8 || $7 != "->" || $8 !~ /^[A-Za-z0-9._+-]+$/ || $8 == "." || $8 == "..") ok = 0 }
    else if (NF != 6) ok = 0
    if (!ok) { print "unsafe entry: " $0; bad = 1 } }
  END { exit bad || NR == 0 }
' /tmp/listing || fail "the archive holds an entry an installer must refuse"
echo "archive: $(wc -l < /tmp/listing) entries, all safe to unpack"

mkdir /tmp/b
tar -xzf "${BUNDLES[0]}" -C /tmp/b
PY=/tmp/b/python/bin/python3.12
SHA="$(sha256sum "$WHEEL" | awk '{print $1}')"
{ cat /tmp/b/requirements.txt; echo "kirocrew[memory-index] @ file://$WHEEL --hash=sha256:$SHA"; } > /tmp/requirements.txt
install_into() {  # <venv>
  "$PY" -I -m venv "$1" && "$1/bin/python" -I -m pip --isolated install --quiet --progress-bar off --no-index \
    --find-links /tmp/b/wheels --only-binary=:all: --require-hashes -r /tmp/requirements.txt
}
install_into /tmp/venv || fail "the offline install failed"
/tmp/venv/bin/python -I -m pip check || fail "pip check refuses the offline install"
export KIROCREW_HOME=/tmp/home
GOT="$(/tmp/venv/bin/kirocrew --version)"
[ "$GOT" = "kirocrew $VERSION" ] || fail "the CLI answered '$GOT', not kirocrew $VERSION"
/tmp/venv/bin/python -I -c '
from kiro_crew.acp import kas_bundle
found = kas_bundle.installed_bundle()
assert found is not None and found.packaged, f"no engine inside the wheel: {found}"
' || fail "the offline install has no engine"
echo "offline install: kirocrew $VERSION on $(uname -m), $(getconf GNU_LIBC_VERSION)"

FIRST="$(find /tmp/b/wheels -name '*.whl' | sort | head -n 1)"
printf x >> "$FIRST"
if install_into /tmp/tampered > /tmp/tampered.log 2>&1; then fail "a changed wheel was installed: $FIRST"; fi
grep -q 'DO NOT MATCH THE HASHES' /tmp/tampered.log || { cat /tmp/tampered.log >&2; fail "a changed wheel failed for another reason"; }
echo "changed wheel refused: $(basename "$FIRST")"
