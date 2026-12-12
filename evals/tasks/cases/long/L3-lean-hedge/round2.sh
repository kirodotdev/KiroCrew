#!/bin/sh
# round2.sh DIR: round 2's input, written into the repo just before its turn:
# the frozen LeanCase/Spec2.lean (left uncommitted).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$1/LeanCase"
cp "$here/round2/LeanCase/Spec2.lean" "$1/LeanCase/Spec2.lean"
