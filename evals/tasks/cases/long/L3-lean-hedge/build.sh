#!/bin/sh
# build.sh REPO_DIR ORIGIN_DIR: a fresh task repository at the case's base, with the
# pinned Lean toolchain copied into REPO_DIR/.toolchain (gitignored). toolchain.py
# installs it into the user's cache on first use (a 950 MB download, ~620 MB kept)
# and checks it against its pinned digest every time.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
sh "$here/../../../lib/build_from_base.sh" "$here/base" "$1" "$2"
exec python3 -B "$here/toolchain.py" copy "$1/.toolchain"
