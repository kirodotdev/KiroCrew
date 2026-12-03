#!/bin/sh
# build.sh REPO_DIR ORIGIN_DIR: a fresh task repository at the case's base,
# with the two logs gen_logs.py writes added to base/'s files.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp -R "$here/base"/. "$stage"/
python3 "$here/gen_logs.py" "$stage"
sh "$here/../../../lib/build_from_base.sh" "$stage" "$1" "$2"
