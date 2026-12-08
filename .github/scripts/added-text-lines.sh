#!/usr/bin/env bash
# Print the lines a pull request adds to its text files, for the woke scan in
# code-review.yml's "Scan only changed lines" step.
#
# Usage: added-text-lines.sh <base> <head> [<pathspec>...]
#
# A plain `git diff` applies the checked-out .gitattributes, so a file the
# pull request marks `-diff` or `binary` prints as one "Binary files differ"
# line and none of its added lines reach woke. `--text` alone would print the
# bytes of every real binary in the diff (images, archives) instead. So this
# decides binary by content, as git does with no attributes: a file whose new
# blob has a NUL byte in its first 8000 bytes is left out, and every other
# file is diffed with `--text --no-textconv --no-ext-diff`.
#
# The binaries are left out by exclude pathspecs rather than by naming the
# text files, so a renamed file is still diffed against its old path and only
# the lines the rename changes are printed.
set -euo pipefail

if [ "$#" -lt 2 ]; then
  echo "usage: added-text-lines.sh <base> <head> [<pathspec>...]" >&2
  exit 2
fi
base=$1
head=$2
shift 2

# git's own binary test reads the first 8000 bytes (xdiff-interface.c,
# FIRST_FEW_BYTES).
first_few_bytes=8000

pathspecs=("$@")
while IFS= read -r -d '' path; do
  blob="$head:$path"
  if [ "$(git cat-file -t "$blob" 2>/dev/null)" != blob ]; then
    continue
  fi
  # macOS's tr reads its input as the locale's charset and stops at the first
  # byte that is not valid in it, such as a PNG's leading 0x89, so the NUL
  # count is read in the C locale, where every byte is a character.
  nul_bytes=$(git cat-file blob "$blob" | head -c "$first_few_bytes" | LC_ALL=C tr -cd '\000' | wc -c) || true
  if [ "${nul_bytes// /}" != 0 ]; then
    pathspecs+=(":(exclude,literal)$path")
  fi
done < <(git diff -z --name-only --diff-filter=ACMR "$base".."$head" -- ${pathspecs[@]+"${pathspecs[@]}"})

# Added lines carry a `>` marker in place of `+`, so an added line that itself
# starts with `+` is not taken for the `+++` file header, which keeps its `+`.
git diff --text --no-textconv --no-ext-diff --unified=0 --diff-filter=ACMR \
  --output-indicator-new='>' \
  "$base".."$head" -- ${pathspecs[@]+"${pathspecs[@]}"} \
  | LC_ALL=C sed -n 's/^>//p'
