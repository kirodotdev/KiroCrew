#!/bin/sh
# kirocrew-image-check: start every program a runner and its leases rely on.
#
# Finding a program on PATH says nothing of whether it runs: one built for
# another libc, or a Python that cannot import Kiro Crew, passes `command -v` and
# fails in the first chat. So this runs each one. Dockerfile.runner runs it as the
# image is built; run it on an image of your own too:
#
#   docker run --rm --user kirocrew --entrypoint kirocrew-image-check <image>
#
# It needs no network, no privileges and no container engine running. `--engine`
# also starts Kiro's own engine and has it answer; an image built without the
# engine (BUNDLE_KAS=0) would download it, so it is asked for.
set -u

WITH_ENGINE=0
[ "${1:-}" = --engine ] && WITH_ENGINE=1
FAILED=0
START_SECONDS=120
OUT=$(mktemp)
trap 'rm -f "$OUT"' EXIT

# starts <what> <command...>: the command runs to its end and exits with 0.
starts() {
    what=$1
    shift
    timeout "$START_SECONDS" "$@" >"$OUT" 2>&1 </dev/null
    code=$?
    if [ "$code" = 0 ]; then
        echo "ok      $what"
        return
    fi
    FAILED=1
    echo "FAILED  $what (exit $code)"
    tail -n 5 "$OUT" | sed 's/^/        /'
}

# Rootless Podman maps users with these; with no arguments they print their usage
# and exit with 1, where one that cannot run exits with 126 or 127.
maps_users() {
    timeout "$START_SECONDS" "$1" >"$OUT" 2>&1 </dev/null
    if [ "$?" = 1 ]; then
        echo "ok      $1"
        return
    fi
    FAILED=1
    echo "FAILED  $1"
    tail -n 5 "$OUT" | sed 's/^/        /'
}

starts docker docker --version
starts dockerd dockerd --version
starts podman podman --version
maps_users newuidmap
maps_users newgidmap
starts "aws (the pool scaler)" aws --version

starts "kirocrew server runner" kirocrew server runner --help
starts "kirocrew server scaler" kirocrew server scaler --help
# In a lease these run isolated (-I), from no folder of Kiro Crew's own.
for module in lease_gateway session_mcp_bridge computer_tools; do
    starts "$module" python3 -I -m "kiro_crew.connected_servers.$module" --help
done

if [ "$WITH_ENGINE" = 1 ]; then
    hello='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{}}}'
    echo "$hello" | timeout "$START_SECONDS" python3 -I -c \
        'from kiro_crew.kirocrew_server.sandboxes.lease_kas_engine import main; main()' >"$OUT" 2>&1
    if grep -q '"id":1,"result"' "$OUT"; then
        echo "ok      Kiro's engine"
    else
        FAILED=1
        echo "FAILED  Kiro's engine did not answer"
        tail -n 5 "$OUT" | sed 's/^/        /'
    fi
fi
exit "$FAILED"
