#!/bin/sh
# build.sh REPO_DIR ORIGIN_DIR: a fresh task repository at the case's base, with the
# generated data, bank statement, FX table, samples and goldens (gen.py) added.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp -R "$here/base"/. "$stage"/
python3 "$here/gen.py" "$stage"
sh "$here/../../../lib/build_from_base.sh" "$stage" "$1" "$2"
