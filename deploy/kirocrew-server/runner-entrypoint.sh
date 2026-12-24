#!/bin/sh
# kirocrew-runner-entrypoint: pick a container engine for this runner, then run it.
#
#   docker run ... <runner image> --server https://crews.example.com --token pcreg_...
#
# Every argument is passed to `kirocrew server runner`. Before that, this
# finds the container engine the runner's lease containers run on, in order:
#
#   1. KIROCREW_RUNNER_ENGINE=docker|podman|none, when set, is used as is.
#   2. The host's Docker, when its socket is mounted at /var/run/docker.sock
#      (`-v /var/run/docker.sock:/var/run/docker.sock`). Lease containers are then
#      the host's siblings of this one; whoever can reach that socket is root on
#      the host, so mount it only on a machine that serves this runner alone.
#   3. Docker in Docker: a dockerd of its own, when the container may run one
#      (`--privileged`, or the Sysbox runtime: `--runtime sysbox-runc`).
#   4. Podman, rootless as the image's kirocrew user, where neither works (a
#      platform that refuses privileged containers). It needs user namespaces and
#      /dev/fuse (or KIROCREW_NESTED_STORAGE=vfs); many hosted container
#      platforms, Fargate among them, allow neither.
#   5. none: the runner can only run lease commands as its own user, which the
#      agent allows only with --ephemeral or --unisolated-leases.
#
# The engine is started with a fixed, minimal environment (env -i), never this
# container's: the runner's token arrives in the environment and must not land
# in a long-lived daemon's. The runner itself then runs as kirocrew (uid 1000).
# The image's own credential scrub (kirocrew-entrypoint) runs last, as before.
set -eu

ENGINE="${KIROCREW_RUNNER_ENGINE:-auto}"
SAFE_PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
RUN_USER=kirocrew
DOCKER_SOCK=/var/run/docker.sock
STATE="${KIROCREW_RUNNER_ENGINE_STATE:-/var/lib/kirocrew-engine}"
WAIT_SECONDS=20

log() { echo "[runner-entrypoint] $*" >&2; }

is_root() { [ "$(id -u)" = 0 ]; }

as_user() {
    if is_root; then
        setpriv --reuid="$RUN_USER" --regid="$RUN_USER" --init-groups -- \
            env -i PATH="$SAFE_PATH" HOME="/home/$RUN_USER" "$@"
    else
        env -i PATH="$SAFE_PATH" HOME="${HOME:-/home/$RUN_USER}" "$@"
    fi
}

wait_for() {
    i=0
    while ! "$@" >/dev/null 2>&1; do
        i=$((i + 1))
        [ "$i" -ge "$WAIT_SECONDS" ] && return 1
        sleep 1
    done
}

# Let the runner's user reach a Docker socket owned by whatever group the host uses.
grant_socket() {
    is_root || return 0
    gid=$(stat -c %g "$DOCKER_SOCK")
    group=$(getent group "$gid" | cut -d: -f1 || true)
    if [ -z "$group" ]; then
        group=docker-host
        groupadd -g "$gid" "$group"
    fi
    usermod -aG "$group" "$RUN_USER"
}

host_docker() {
    [ -S "$DOCKER_SOCK" ] && docker -H "unix://$DOCKER_SOCK" info >/dev/null 2>&1
}

start_dockerd() {
    is_root || return 1
    command -v dockerd >/dev/null 2>&1 || return 1
    mkdir -p "$STATE/docker"
    env -i PATH="$SAFE_PATH" dockerd \
        --data-root "$STATE/docker" \
        --host "unix://$DOCKER_SOCK" \
        --group docker \
        >"$STATE/dockerd.log" 2>&1 &
    if wait_for docker -H "unix://$DOCKER_SOCK" info; then
        return 0
    fi
    log "dockerd did not start (no --privileged or Sysbox?); its last lines:"
    tail -n 5 "$STATE/dockerd.log" >&2 || true
    pkill -x dockerd 2>/dev/null || true
    return 1
}

user_podman() {
    command -v podman >/dev/null 2>&1 || return 1
    as_user podman info >/dev/null 2>&1
}

if [ "$ENGINE" = auto ]; then
    if host_docker; then
        ENGINE=docker
        grant_socket
        log "using the host's Docker through $DOCKER_SOCK"
    elif start_dockerd; then
        ENGINE=docker
        log "running Docker in Docker"
    elif user_podman; then
        ENGINE=podman
        log "Docker in Docker is not possible here; using rootless Podman"
    else
        ENGINE=none
        log "no container engine works here; lease commands can only run as this runner's user"
    fi
elif [ "$ENGINE" = docker ] && ! host_docker; then
    start_dockerd || { log "KIROCREW_RUNNER_ENGINE=docker but Docker cannot run here"; exit 1; }
elif [ "$ENGINE" = docker ]; then
    grant_socket
fi

# The runner's own state (its token) lives in the kirocrew home's volume.
if is_root; then
    exec setpriv --reuid="$RUN_USER" --regid="$RUN_USER" --init-groups -- \
        env HOME="/home/$RUN_USER" USER="$RUN_USER" \
        kirocrew-entrypoint server runner --engine "$ENGINE" "$@"
fi
exec kirocrew-entrypoint server runner --engine "$ENGINE" "$@"
