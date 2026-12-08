#!/bin/bash
# Regenerate the Crew API client from the spec, or check that what is checked in
# is what the spec gives now.
#
#   packages/crew-sdk/tools/regenerate.sh            rewrite spec/ and typescript/src/generated/
#   packages/crew-sdk/tools/regenerate.sh --check    write nothing; exit 1 and show the diff when they differ
#
# The check is the CI drift check (.github/workflows/crew-sdk.yml): it fails when
# someone changed the spec and did not regenerate, and when someone edited
# generated code by hand.
#
# Needs Node 20+ and a Python 3.10+ with PyYAML (CREW_SDK_PYTHON, default python3).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
PY="${CREW_SDK_PYTHON:-python3}"
SPEC_REL="spec/crew-api.openapi.json"
TS_REL="typescript/src/generated"
MODE="write"
[ "${1:-}" = "--check" ] && MODE="check"

# The generator, at the exact version in tools/package-lock.json.
[ -d "$HERE/node_modules/@hey-api/openapi-ts" ] || (cd "$HERE" && npm ci --silent --no-audit --no-fund)

if [ "$MODE" = "check" ]; then
  OUT="$(mktemp -d)"
  trap 'rm -rf "$OUT"' EXIT
else
  OUT="$ROOT"
  rm -rf "${ROOT:?}/$TS_REL"
fi
mkdir -p "$OUT/spec" "$OUT/$TS_REL"

# 1. One bundled document of the operations the gateway serves.
"$PY" "$HERE/build_spec.py" --out "$OUT/$SPEC_REL"

# 2. TypeScript: types, one function per operation, a fetch client.
(cd "$HERE" && CREW_SDK_SPEC="$OUT/$SPEC_REL" CREW_SDK_TS_OUT="$OUT/$TS_REL" \
  npx --no-install openapi-ts -f openapi-ts.config.mjs --silent --no-log-file >/dev/null 2>&1) \
  || { echo "openapi-ts failed; run it without --silent to see why"; exit 2; }

# 3. The hash of the spec the code was made from; test/test_crew_sdk_spec.py compares it.
"$PY" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' \
  "$OUT/$SPEC_REL" >"$OUT/$TS_REL/spec.sha256"

if [ "$MODE" = "check" ]; then
  rc=0
  for rel in "$SPEC_REL" "$TS_REL"; do
    diff -r -u "$ROOT/$rel" "$OUT/$rel" >"$OUT/diff.txt" 2>&1 || {
      rc=1
      echo "DRIFT in packages/crew-sdk/$rel:"
      head -40 "$OUT/diff.txt"
    }
  done
  [ "$rc" = 0 ] && echo "no drift: the spec and the TypeScript client match docs/request-for-change/assets/crew-api/" \
    || echo "Run packages/crew-sdk/tools/regenerate.sh and commit the result. Never edit generated files by hand."
  exit "$rc"
fi
echo "regenerated: packages/crew-sdk/$SPEC_REL, packages/crew-sdk/$TS_REL"
