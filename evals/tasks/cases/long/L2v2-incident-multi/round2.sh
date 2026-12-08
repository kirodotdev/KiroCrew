#!/bin/sh
# round2.sh REPO_DIR: round 2's input, written into the folder just before its turn:
# the CRM export customers.csv.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
python3 "$here/gen.py" --customers "$1"
