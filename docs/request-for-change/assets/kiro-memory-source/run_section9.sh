#!/usr/bin/env bash
# One signed-in run of the kit, in the README's order. Read the results with the
# README's "Reading the results" table.
# Prints the steps and does nothing unless --run is given. Writes made-up
# kc-test- memories only (the seed and the write passes). It does not set
# KC_TEST_POD: you export it yourself, on a throwaway TEST account, and the
# probe's own guard refuses without it. Memory sync stays OFF until the second
# pause. Two steps wait for you: deleting down to 100 memories, then turning
# sync on. A step that records an error stops the run.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
probe=(python3 "$here/kiro_memory_probe.py" --run)
if [ "$#" -ne 1 ] || [ "$1" != "--run" ]; then
  cat <<'STEPS'
DRY RUN, nothing sent. Export KC_TEST_POD=1 yourself first, with memory sync OFF.
With --run, in this order:
  --label seed --seed 1000 --repeat 1           (writes: 1,000 made-up memories)
  --label n1000 --init crew                     (items 1, 2; the 1,000 row)
  --label optout --init optout --repeat 3       (the control)
  --label store-full --write-pass --repeat 1    (item 10: storeFull, at 1,000)
  (you) sync still OFF: delete made-up memories down to 100 in Kiro CLI
  --label n100                                  (the 100 row; records sync status)
  --label write-sync-off --write-pass --repeat 10   (items 9, 10, 11, below capacity)
  (you) turn memory sync ON, change a memory on another device
  --label first-call --repeat 1                 (item 5; records sync status)
  --label write-sync-on --write-pass --repeat 10    (item 11, below capacity; item 4)
STEPS
  exit 0
fi
if [ "${KC_TEST_POD-}" != "1" ]; then
  echo "refused: export KC_TEST_POD=1 yourself, on a throwaway TEST account" >&2
  exit 1
fi
# One run per results folder, so no step's file can be read as another run's.
if compgen -G "results/*.json" > /dev/null; then
  echo "refused: results/ already holds a run; move it aside first" >&2
  exit 1
fi
mkdir -p results
run_id="$(date -u +%Y%m%dT%H%M%SZ)-$$"
{ echo "run_id: $run_id"; kiro-cli --version; } > results/kiro-cli-version.txt
probe+=(--run-id "$run_id")
step() {
  # Run one probe step; stop when its file records an error, a failed initialize,
  # or a failed seed import. (A failed list is not checked: the optout control expects one.)
  local out
  out="$("${probe[@]}" "$@")"
  echo "$out"
  python3 -c 'import json,sys; p=json.load(open(sys.argv[1]))["probe"]; bad = p.get("error") or dict(p.get("initialize") or {}).get("outcome") != "ok" or ("seed" in p and p["seed"].get("outcome") != "ok"); sys.exit(1 if bad else 0)' "${out#wrote }" \
    || { echo "stopped: that step recorded an error; see the file above" >&2; exit 1; }
}
step --label seed --seed 1000 --repeat 1
step --label n1000 --init crew
step --label optout --init optout --repeat 3
step --label store-full --write-pass --repeat 1
echo "Next: with memory sync OFF, get down to 100 memories: delete in Kiro CLI's /memories view, or"
echo "delete the test account's memories and reseed with this run's id:"
printf '  python3 %q --run --run-id %q --label reseed --seed 100 --repeat 1\n' "$here/kiro_memory_probe.py" "$run_id"
read -r -p "Press Enter when the store holds 100. " _
step --label n100
step --label write-sync-off --write-pass --repeat 10
read -r -p "Turn memory sync ON and change a memory on another device, then press Enter. " _
step --label first-call --repeat 1
step --label write-sync-on --write-pass --repeat 10
echo "done: run $run_id; read results/ with the README's 'Reading the results' table"
