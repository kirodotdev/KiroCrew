#!/bin/sh
# kirocrew-nested-run: run one lease command with a container engine of its own.
#
# A runner starts a container_nested lease command as
#   <engine> run ... --entrypoint kirocrew-nested-run <lease image> /bin/sh -c <command>
# with KIROCREW_NESTED_ENGINE (docker or podman) and KIROCREW_NESTED_ROOT (a folder
# under the lease's /workspace) set. This starts that engine, runs the command
# with `docker` reaching it, and stops the engine when the command ends, so
# nothing outlives the command but the engine's state in the lease's folder
# (images and build caches survive from one command to the next).
#
#   docker  The container is root (Sysbox maps it to an unprivileged host user,
#           or the operator chose --nested privileged): start dockerd, then run
#           the command as the unprivileged kirocrew user in the docker group.
#   podman  The container is the image's kirocrew user (uid 1000): run rootless
#           Podman's API service on a socket and point DOCKER_HOST at it, so
#           `docker` and `docker compose` work through Podman. With
#           KIROCREW_NESTED_STORAGE=vfs (no /dev/fuse on the runner host) it uses
#           the vfs storage driver, slower but needing no device.
#
# Neither engine is started with the command's environment: each gets a fixed,
# minimal one (env -i), so nothing the command was handed lands in a long-lived
# process's environment.
set -eu

ENGINE="${KIROCREW_NESTED_ENGINE:-}"
ROOT="${KIROCREW_NESTED_ROOT:-/workspace/.kirocrew-engine}"
STORAGE="${KIROCREW_NESTED_STORAGE:-overlay}"
SAFE_PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
WAIT_SECONDS=30

if [ "$#" -eq 0 ]; then
    echo "kirocrew-nested-run: no command to run" >&2
    exit 2
fi

wait_for() {
    i=0
    while ! "$@" >/dev/null 2>&1; do
        i=$((i + 1))
        if [ "$i" -ge "$WAIT_SECONDS" ]; then
            return 1
        fi
        sleep 1
    done
}

case "$ENGINE" in
docker)
    if [ "$(id -u)" != 0 ]; then
        echo "kirocrew-nested-run: nested Docker starts as root (sysbox or privileged)" >&2
        exit 2
    fi
    mkdir -p "$ROOT/docker"
    env -i PATH="$SAFE_PATH" dockerd \
        --data-root "$ROOT/docker" \
        --host unix:///var/run/docker.sock \
        --group docker \
        >"$ROOT/dockerd.log" 2>&1 &
    ENGINE_PID=$!
    trap 'kill "$ENGINE_PID" 2>/dev/null || true; wait "$ENGINE_PID" 2>/dev/null || true' EXIT
    if ! wait_for docker info; then
        echo "kirocrew-nested-run: dockerd did not start; its log:" >&2
        tail -n 20 "$ROOT/dockerd.log" >&2 || true
        exit 1
    fi
    # The workspace belongs to the runner's user; the command runs as kirocrew.
    set +e
    setpriv --reuid=1000 --regid=1000 --init-groups --reset-env -- \
        env PATH="$SAFE_PATH" HOME=/workspace DOCKER_HOST=unix:///var/run/docker.sock \
        KIROCREW_LEASE_ID="${KIROCREW_LEASE_ID:-}" "$@"
    CODE=$?
    exit "$CODE"
    ;;
podman)
    RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/kirocrew-runtime-$(id -u)}"
    mkdir -p "$ROOT/podman" "$RUNTIME_DIR"
    chmod 700 "$RUNTIME_DIR"
    SOCKET="$RUNTIME_DIR/podman.sock"
    # One storage for the API service and a `podman` the command runs itself.
    CONF="$ROOT/podman/storage.conf"
    printf '[storage]\ndriver = "%s"\ngraphroot = "%s"\nrunroot = "%s"\n' \
        "$STORAGE" "$ROOT/podman/storage" "$RUNTIME_DIR/storage" >"$CONF"
    # No usable tap device (the runner host has no /dev/net/tun, or keeps it
    # root-only): nested containers share this container's network instead.
    NET_CONF="$ROOT/podman/containers.conf"
    if [ -c /dev/net/tun ] && [ -r /dev/net/tun ] && [ -w /dev/net/tun ]; then
        : >"$NET_CONF"
    else
        printf '[containers]\nnetns = "host"\n' >"$NET_CONF"
    fi
    env -i PATH="$SAFE_PATH" HOME="$ROOT" XDG_RUNTIME_DIR="$RUNTIME_DIR" \
        CONTAINERS_STORAGE_CONF="$CONF" CONTAINERS_CONF_OVERRIDE="$NET_CONF" \
        podman system service --time=0 "unix://$SOCKET" \
        >"$ROOT/podman.log" 2>&1 &
    ENGINE_PID=$!
    trap 'kill "$ENGINE_PID" 2>/dev/null || true; wait "$ENGINE_PID" 2>/dev/null || true' EXIT
    if ! wait_for test -S "$SOCKET"; then
        echo "kirocrew-nested-run: podman did not start; its log:" >&2
        tail -n 20 "$ROOT/podman.log" >&2 || true
        exit 1
    fi
    # DOCKER_BUILDKIT=0: `docker build` uses Podman's own builder through the
    # API instead of starting a BuildKit container.
    export DOCKER_HOST="unix://$SOCKET" CONTAINERS_STORAGE_CONF="$CONF" \
        CONTAINERS_CONF_OVERRIDE="$NET_CONF" XDG_RUNTIME_DIR="$RUNTIME_DIR" DOCKER_BUILDKIT=0
    set +e
    "$@"
    CODE=$?
    exit "$CODE"
    ;;
*)
    echo "kirocrew-nested-run: KIROCREW_NESTED_ENGINE must be docker or podman" >&2
    exit 2
    ;;
esac
