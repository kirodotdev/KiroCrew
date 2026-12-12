#!/bin/sh
# build.sh REPO_DIR ORIGIN_DIR: a fresh task repository at the case's base, with the
# six service logs and the deploy list gen.py writes (about 40 MB) added.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp -R "$here/base"/. "$stage"/
python3 "$here/gen.py" "$stage"
sh "$here/../../../lib/build_from_base.sh" "$stage" "$1" "$2"
