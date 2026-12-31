#!/bin/sh
# Run a command in a network namespace that has only loopback, without root.
#
#   test/kas_real/loopback_netns.sh <command> [args...]
#
# The outer user namespace maps the caller to root, which is what may bring the new
# namespace's loopback up. The command itself then runs in an inner user namespace
# that maps the caller's own uid and gid back, so it is not root: Crew refuses to run
# a provider as root. Every process the command starts, child or native module,
# shares the namespace, so nothing has a route to any address but 127.0.0.1.
#
# Fails, and runs nothing, where the host cannot make a user namespace.
set -eu
uid="$(id -u)"
gid="$(id -g)"
exec unshare --user --map-root-user --net -- /bin/sh -c '
  set -eu
  ip link set lo up
  uid="$1"; gid="$2"; shift 2
  KAS_E2E_NETNS=1; export KAS_E2E_NETNS
  exec unshare --user --map-user="$uid" --map-group="$gid" -- "$@"
' kas-e2e-netns "$uid" "$gid" "$@"
