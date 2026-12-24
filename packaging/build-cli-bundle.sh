#!/usr/bin/env bash
# Build the CLI bundle for this machine's CPU: one archive holding a pinned
# Python and every dependency wheel of an already published nightly, so an
# install can run with no other download than the bundle and the Crew wheel.
#
#   packaging/build-cli-bundle.sh <out-dir> [<version>]
#
# <version> defaults to the one feed/nightly/latest-cli.json serves. The release
# is read from the public CDN and its signed manifests are verified first, so
# this needs no credentials and never touches the release that built the wheel.
# It writes into <out-dir>:
#
#   kirocrew-bundle-<version>-<tag>.tar.gz   python/ wheels/ requirements.txt
#                                            THIRD-PARTY-NOTICES.txt
#   kirocrew-<version>-py3-none-<tag>.whl    the published wheel, for the gate
#
# WHERE THE HASHES COME FROM. requirements.txt pins every wheel by sha256, but
# only usearch and numkong have a reviewed lock in the repository
# (accelerator_locks/memory-index.txt), and those two must match it. Every other
# dependency is resolved from PyPI by pip when this runs, as a default cli.sh
# install on the release's date would, and hashed as downloaded: its hash proves the
# bundle was not changed afterwards, not that PyPI served a good file.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:?usage: build-cli-bundle.sh <out-dir> [<version>]}"
VERSION="${2:-}"
CDN_BASE="https://download.crew.kiro.dev"
PUBLIC_KEY="$ROOT/packaging/signing/cli-manifest-public.pem"
BUNDLE_MANIFEST="$ROOT/packaging/signing/cli-bundle-manifest.py"

die() { echo "::error::$*" >&2; exit 1; }

# shellcheck source=packaging/pins/python-standalone.env
. "$ROOT/packaging/pins/python-standalone.env"
# shellcheck source=packaging/cli-bundle-image.sh
. "$ROOT/packaging/cli-bundle-image.sh"
case "$BUNDLE_ARCH" in
  x86_64) PBS_SHA256="$PBS_SHA256_X86_64" ;;
  aarch64) PBS_SHA256="$PBS_SHA256_AARCH64" ;;
esac

mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/stage"
mkdir -p "$STAGE/wheels" "$WORK/in"

fetch() { curl -fsS --proto '=https' --retry 5 --retry-delay 30 --retry-all-errors -o "$2" "$1"; }

# ── The published release ────────────────────────────────────────────────────
if [ -z "$VERSION" ]; then
  fetch "$CDN_BASE/feed/nightly/latest-cli.json" "$WORK/latest-cli.json"
  python3 "$ROOT/packaging/signing/cli-manifest.py" verify --manifest "$WORK/latest-cli.json" \
    --public-key "$PUBLIC_KEY" --expected-channel nightly --artifact-base "$CDN_BASE"
  VERSION="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$WORK/latest-cli.json")"
fi
[[ "$VERSION" =~ ^[A-Za-z0-9][A-Za-z0-9._+]{0,127}$ ]] || die "not a release version: $VERSION"
PREFIX="$CDN_BASE/cli/nightly/$VERSION"
WHEEL="kirocrew-$VERSION-py3-none-$BUNDLE_TAG.whl"
fetch "$PREFIX/cli-manifest-$BUNDLE_TAG.json" "$WORK/wheel-manifest.json"
fetch "$PREFIX/$WHEEL" "$WORK/in/$WHEEL"
python3 "$BUNDLE_MANIFEST" verify-wheel --wheel-manifest "$WORK/wheel-manifest.json" \
  --wheel "$WORK/in/$WHEEL" --channel nightly --version "$VERSION" --tag "$BUNDLE_TAG" \
  --artifact-base "$CDN_BASE" --public-key "$PUBLIC_KEY"

# ── Python ───────────────────────────────────────────────────────────────────
PBS_NAME="cpython-$PBS_PYTHON+$PBS_RELEASE-$BUNDLE_ARCH-unknown-linux-gnu-install_only_stripped.tar.gz"
curl -fsSL --proto '=https' --proto-redir '=https' --retry 5 --retry-delay 30 --retry-all-errors \
  -o "$WORK/python.tar.gz" \
  "https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_RELEASE/${PBS_NAME/+/%2B}"
echo "$PBS_SHA256  $WORK/python.tar.gz" | sha256sum -c - || die "python-build-standalone sha256 mismatch"
tar -xzf "$WORK/python.tar.gz" -C "$STAGE"
# The terminfo links point through `../`. Every link left in the bundle names a
# file in its own directory, so an unpacker can refuse any other link.
find "$STAGE/python" -type l -lname '*/*' -print0 | while IFS= read -r -d '' link; do
  target="$(readlink -f "$link")"
  case "$target" in "$STAGE/python/"*) ;; *) die "link leaves the Python tree: $link" ;; esac
  rm "$link"
  cp "$target" "$link"
done

# ── Dependency wheels ────────────────────────────────────────────────────────
# pip runs inside the glibc 2.28 image, so it picks the wheels a host at the
# platform wheel's floor can run. Wheels only: nothing is built or executed.
# Only files on PyPI by the wheel manifest's signed pub_date (the source commit's
# time, not the hour the release went out) are taken, so newer releases do not
# change a rebuild, and a lane that stopped half way through its uploads can finish. shortcut: a file PyPI yanks in between still changes the
# archive, and that version then gets no bundle; keep the first archive for the
# retry if that ever happens.
PUB_DATE="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pub_date"])' "$WORK/wheel-manifest.json")"
LOCK="$WORK/in/memory-index.lock"
unzip -p "$WORK/in/$WHEEL" kiro_crew/accelerator_locks/memory-index.txt > "$LOCK"
awk '/^[a-z0-9].*==/ {print $1}' "$LOCK" > "$WORK/in/constraints.txt"
[ -s "$WORK/in/constraints.txt" ] || die "the wheel's memory-index lock names no package"
in_image() {  # <network> <directory to mount as /bundle> <command...>
  local network="$1" tree="$2"; shift 2
  docker run --rm --network "$network" --user "$(id -u):$(id -g)" \
    -e HOME=/tmp -e PIP_NO_CACHE_DIR=1 -e PIP_DISABLE_PIP_VERSION_CHECK=1 \
    -v "$tree:/bundle" -v "$WORK/in:/in:ro" -v "$ROOT/packaging:/packaging:ro" \
    "$BUNDLE_IMAGE" "$@"
}
in_image bridge "$STAGE" /bundle/python/bin/python3.12 -I -m pip --isolated download --quiet \
  --only-binary=:all: --uploaded-prior-to "$PUB_DATE" --constraint /in/constraints.txt --dest /bundle/wheels \
  "kirocrew[memory-index] @ file:///in/$WHEEL"
rm -f "$STAGE/wheels/$WHEEL"

# ── The lock ─────────────────────────────────────────────────────────────────
for path in "$STAGE"/wheels/*; do
  file="$(basename "$path")"
  [[ "$file" =~ ^([A-Za-z0-9_.]+)-([A-Za-z0-9_.+]+)-[A-Za-z0-9_.-]+\.whl$ ]] || die "unexpected file in wheels/: $file"
  name="${BASH_REMATCH[1]}"; pin="$name==${BASH_REMATCH[2]}"
  sha="$(sha256sum "$path" | awk '{print $1}')"
  if grep -qxF -- "$pin" "$WORK/in/constraints.txt"; then
    grep -qF -- "--hash=sha256:$sha" "$LOCK" || die "$file is not a wheel the memory-index lock lists"
    echo "checked against the repository lock: $pin"
  fi
  echo "$pin --hash=sha256:$sha" >> "$STAGE/requirements.txt"
done
while IFS= read -r pin; do
  grep -qF -- "$pin --hash=" "$STAGE/requirements.txt" || die "locked package $pin is not in the bundle"
done < "$WORK/in/constraints.txt"

# ── Notices ──────────────────────────────────────────────────────────────────
# python_notices.py reads installed distributions, so the wheels are installed
# once into a venv. It fails on a dependency with no license text. An installed
# package can run code when Python starts, so this works on a throwaway copy:
# nothing here can write to the wheels and hashes checked above.
COPY="$WORK/notices"
cp -a "$STAGE" "$COPY"
in_image none "$COPY" /bundle/python/bin/python3.12 -I -m venv /bundle/venv
in_image none "$COPY" /bundle/venv/bin/python -I -m pip --isolated install --quiet --no-index \
  --find-links /bundle/wheels --only-binary=:all: --require-hashes -r /bundle/requirements.txt
in_image none "$COPY" /bundle/venv/bin/python -B -I /packaging/python_notices.py \
  --extra-licenses /packaging/python-licenses --output /bundle/notices.txt
# That code could also have left a link here, and this read is outside the container.
{ [ -f "$COPY/notices.txt" ] && [ ! -L "$COPY/notices.txt" ]; } || die "the notices output is not a plain file"
# The venv's pip is the bundled Python's own; everything else is in wheels/.
sed -e 's#^  venv/\(lib/python3\.12/site-packages/pip-\)#  python/\1#' \
  -e 's#^  venv/lib/python3\.12/site-packages/#  in its wheel: #' \
  "$COPY/notices.txt" > "$STAGE/THIRD-PARTY-NOTICES.txt"
# Running the bundled Python left bytecode in its tree, stamped with this run's
# times. Without it the same inputs give the same archive.
find "$STAGE/python" -type d -name __pycache__ -prune -exec rm -rf {} +

# ── The archive ──────────────────────────────────────────────────────────────
# Names, owners, modes and times are fixed, so the same files give the same bytes.
BUNDLE="$OUT/kirocrew-bundle-$VERSION-$BUNDLE_TAG.tar.gz"
tar --sort=name --format=gnu --owner=0 --group=0 --numeric-owner --mtime=@0 --mode='u+rwX,go+rX,go-w' \
  -C "$STAGE" -cf - THIRD-PARTY-NOTICES.txt python requirements.txt wheels | gzip -9n > "$BUNDLE"
cp "$WORK/in/$WHEEL" "$OUT/$WHEEL"
echo "Built $(basename "$BUNDLE"): $(wc -c < "$BUNDLE") bytes, $(wc -l < "$STAGE/requirements.txt") wheels, Python $PBS_PYTHON"
