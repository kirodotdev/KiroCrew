#!/bin/sh
# round2.sh REPO_DIR: round 2's input, written into the repo just before its turn:
# the April export and Finance's April figures (left uncommitted).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
python3 "$here/gen.py" --april "$1"
