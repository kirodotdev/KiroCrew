#!/usr/bin/env bash
# Install and update Crew with `cli.sh --bundle` where only the download host exists.
#
#   scripts/cli_bundle_e2e/run.sh <build-cli-bundle.sh output directory>
#
# The container has no network; serve.py answers as download.crew.kiro.dev on its
# loopback, with releases make.py signed with a throwaway key.
set -u
if [ "${1:-}" != --inside ]; then
  set -e
  HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  STAGED="$(mktemp -d)"
  trap 'rm -rf "$STAGED"' EXIT
  python3 "$HERE/make.py" "$HERE/../.." "${1:?usage: run.sh <dir>}" "$STAGED/t"
  # shellcheck source=packaging/cli-bundle-image.sh
  . "$HERE/../../packaging/cli-bundle-image.sh"
  docker run --rm --network none --tmpfs /small:size=150m -v "$STAGED/t:/t:ro" -v "$HERE:/e2e:ro" \
    "$BUNDLE_IMAGE" bash /e2e/run.sh --inside
  exit
fi
[ "$(ls /sys/class/net)" = lo ] || { echo "has a network"; exit 1; }
cp -r /t/cdn /cdn
echo "127.0.0.1 download.crew.kiro.dev" >> /etc/hosts
export CURL_CA_BUNDLE=/t/tls.pem SSL_CERT_FILE=/t/tls.pem
python3 /e2e/serve.py 2>/tmp/serve.log &
for _ in $(seq 100); do [ -e /tmp/ready ] && break; sleep 0.2; done
[ -e /tmp/ready ] || { echo "the download host did not start"; cat /tmp/serve.log; exit 1; }
TAG=$(ls /cdn/cli/nightly/9.0.0.dev1 | sed -n 's/^cli-bundle-manifest-\(.*\)\.json$/\1/p')
FEED=/cdn/feed/nightly/latest-cli-bundle-$TAG.json; mkdir -p "$(dirname "$FEED")"
V1=/cdn/cli/nightly/9.0.0.dev1; V2=/cdn/cli/nightly/9.0.0.dev2
serve() { cp "$1/cli-bundle-manifest-$TAG.json" "$FEED"; }
KC=$HOME/.local/bin/kirocrew
bad=0
ok() { echo "PASS $1"; }
no() { echo "FAIL $1"; bad=1; tail -n 25 /tmp/log; }
install() { sh /cdn/cli.sh --channel nightly "$@" > /tmp/log 2>&1; }
nothing() { [ ! -e "$HOME/.kiro/crew-venv" ] && [ -z "$(ls "$HOME/.kiro/crew-python" 2>/dev/null)" ]; }
tamper() { python3 -c 'import sys; f = open(sys.argv[1], "r+b"); f.seek(5000); b = f.read(1)[0]; f.seek(5000); f.write(bytes([b ^ 1]))' "$1"; }
refuse() {  # <name> <expected words>
  if install --bundle; then no "$1: installed"; elif ! grep -q "$2" /tmp/log; then no "$1: other reason"; elif nothing; then ok "$1"; else no "$1: left files"; fi
}

serve $V1
B=$V1/kirocrew-bundle-9.0.0.dev1-$TAG.tar.gz; cp "$B" /tmp/good
tamper "$B"; refuse "tampered bundle" "mismatch"
head -c 1000000 /tmp/good > "$B"; refuse "truncated bundle" "mismatch"
cp /tmp/good "$B"
grep -v '"signature"' $V1/cli-bundle-manifest-$TAG.json > "$FEED"; refuse "unsigned manifest" "signature verification failed"
sed 's/2026-12-24T00/2026-12-25T00/' $V1/cli-bundle-manifest-$TAG.json > "$FEED"; refuse "edited manifest" "signature verification failed"
cp $V1/cli-manifest-$TAG.json "$FEED"; refuse "wheel manifest in its place" "does not match"
cp $V1/wrong-cpu.json "$FEED"; refuse "bundle for another CPU" "does not match"
serve /cdn/cli/nightly/8.0.0.dev1; refuse "release older than --bundle" "never updated"
rm "$FEED"; refuse "release with no bundle" "no signed bundle"
serve $V1

# Capture pip's own log if configuration or environment overrides reach it, even on a quiet update.
other=https://wheels.invalid
export PIP_INDEX_URL=$other/index PIP_EXTRA_INDEX_URL=$other/extra PIP_FIND_LINKS=$other/env PIP_NO_INDEX=0
export PIP_CONFIG_FILE=/tmp/override.conf PIP_LOG=/tmp/pip-install.log PIP_RETRIES=0
export UV_INDEX_URL=$other/uv UV_PYTHON_INSTALL_MIRROR=$other/python
mkdir -p ~/.config/pip || exit 1
for conf in /etc/pip.conf ~/.config/pip/pip.conf "$PIP_CONFIG_FILE"; do
  printf '[install]\nfind-links = %s%s\nlog = %s\nretries = 0\n' "$other" "$conf" "$PIP_LOG" > "$conf" || exit 1
done
# Compare distinct successful requests: update can check the same feed more than once.
check_sources() {  # <version> [additional expected requests]
  local base=/cli/nightly/$1
  if grep -Fm1 'wheels.invalid' "$PIP_LOG" /tmp/log; then no "$1 used external package source"; fi
  diff -u <(printf '%s 200\n' "${FEED#/cdn}" "$base/kirocrew-$1-py3-none-$TAG.whl" \
    "$base/kirocrew-bundle-$1-$TAG.tar.gz" "${@:2}" | sort) <(sort -u /tmp/requests) || no "$1 unexpected downloads"
}
: > "$PIP_LOG" || exit 1
: > /tmp/requests; s=$(date +%s)
if install --bundle && $KC --version | grep -qx 'kirocrew 9.0.0.dev1' && [ "$(cat ~/.kiro/crew/python-mode)" = bundle ] && [ -e ~/.kiro/crew-venv.bundle ]; then ok "fresh install ($(($(date +%s) - s)) s)"; else no "fresh install"; fi
check_sources 9.0.0.dev1 "${V1#/cdn}/cli-manifest-$TAG.json"
echo "-- downloads"; cat /tmp/requests
"$HOME/.kiro/crew-venv/bin/python" -c 'import sys; print("python", sys.base_prefix)'
PY1=$(ls -d ~/.kiro/crew-python/*)

serve $V2
cp $V2/kirocrew-bundle-9.0.0.dev2-$TAG.tar.gz /tmp/good2
tamper $V2/kirocrew-bundle-9.0.0.dev2-$TAG.tar.gz
if $KC update > /tmp/log 2>&1; then no "update with a tampered bundle succeeded"; elif grep -q 'SHA-256 mismatch' /tmp/log && $KC --version | grep -qx 'kirocrew 9.0.0.dev1'; then ok "failed update keeps the old version"; else no "failed update"; fi
cp /tmp/good2 $V2/kirocrew-bundle-9.0.0.dev2-$TAG.tar.gz
: > "$PIP_LOG" || exit 1
: > /tmp/requests; s=$(date +%s)
if $KC update > /tmp/log 2>&1 && $KC --version | grep -qx 'kirocrew 9.0.0.dev2'; then ok "update ($(($(date +%s) - s)) s)"; else no "update"; fi
check_sources 9.0.0.dev2
echo "-- downloads"; cat /tmp/requests

serve $V1
if sh /cdn/cli.sh > /tmp/log 2>&1 && $KC --version | grep -qx 'kirocrew 9.0.0.dev1' && grep -q 'recorded bundle choice' /tmp/log; then ok "re-run with no option stays on the bundle and its channel"; else no "re-run with no option"; fi
[ -x "$PY1/python/bin/python3.12" ] && ok "earlier Python kept" || no "earlier Python kept"
BEFORE=$(ls ~/.kiro/crew-python | wc -l)
tamper "$B"
if install; then no "tampered re-run succeeded"; elif grep -q mismatch /tmp/log && $KC --version | grep -qx 'kirocrew 9.0.0.dev1' && [ "$(ls ~/.kiro/crew-python | wc -l)" = "$BEFORE" ]; then ok "failed re-run keeps the old version"; else no "failed re-run"; fi
cp /tmp/good "$B"

rm -rf ~/.kiro ~/.local
if [ -d /small ]; then
  TMPDIR=/small sh /cdn/cli.sh --channel nightly --bundle > /tmp/log 2>&1 && no "small disk installed" || { grep -q 'needs about' /tmp/log && nothing && ok "small disk refused before any download" || no "small disk refusal"; }
  sed 's/_require_free_mb "${TMP%\/\*}" [0-9]*/_require_free_mb "${TMP%\/*}" 1/' /cdn/cli.sh > /tmp/cli2.sh
  TMPDIR=/small sh /tmp/cli2.sh --channel nightly --bundle > /tmp/log 2>&1 && no "full disk installed" || { grep -q 'the disk filled up' /tmp/log && nothing && ok "disk full while unpacking leaves nothing" || no "disk full while unpacking"; }
fi
if sh /cdn/cli.sh --channel nightly --bundle --system-python > /tmp/log 2>&1; then no "system python"; elif grep -q bundle /tmp/log; then no "--system-python used the bundle"; else ok "--system-python after --bundle ignores the bundle"; fi
exit $bad
