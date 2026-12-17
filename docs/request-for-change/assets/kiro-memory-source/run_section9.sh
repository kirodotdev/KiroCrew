#!/usr/bin/env bash
# One signed-in run of the kit, in the README's order, then the §9 answers.
# Prints the steps and does nothing unless --run is given. Writes made-up
# kc-test- memories only (the seed and the write passes). Two steps wait for
# the person: deleting down to 100 memories, and turning memory sync on.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
probe=(python3 "$here/kiro_memory_probe.py" --run)
steps=(
  "seed --seed 1000 --repeat 1"
  "n1000 --init crew"
  "optout --init optout --repeat 3"
  "write-sync-off --write-pass --repeat 10"
)
if [ "$#" -ne 1 ] || [ "$1" != "--run" ]; then
  echo "DRY RUN, nothing sent. With --run, in this order:"
  for s in "${steps[@]}"; do echo "  kiro_memory_probe.py --run --label $s"; done
  echo "  (you) delete made-up memories down to 100 in Kiro CLI, then: --label n100"
  echo "  (you) turn memory sync on, change a memory on another device, then:"
  echo "        --label first-call --repeat 1 ; --label write-sync-on --write-pass --repeat 10"
  echo "  fill_section9.py results --kiro-cli-version \"\$(kiro-cli --version)\""
  exit 0
fi
export KC_TEST_POD=1
version="$(kiro-cli --version)"
for s in "${steps[@]}"; do
  read -r label rest <<<"$s"
  # shellcheck disable=SC2086
  "${probe[@]}" --label "$label" $rest
done
read -r -p "Delete made-up memories down to 100 in Kiro CLI, then press Enter. " _
"${probe[@]}" --label n100
read -r -p "Turn memory sync on and change a memory on another device, then press Enter. " _
"${probe[@]}" --label first-call --repeat 1
"${probe[@]}" --label write-sync-on --write-pass --repeat 10
python3 "$here/fill_section9.py" results --kiro-cli-version "$version"
