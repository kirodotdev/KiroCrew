#!/usr/bin/env bash
# One runner: main and new, in the order given, in-process then through a test gateway.
# usage: drive.sh MAIN_SRC NEW_SRC main-first|new-first OUT_DIR
set -euo pipefail
main_src="$1"; new_src="$2"; order="$3"; out="$4"
here="$(cd "$(dirname "$0")" && pwd)"
py="${PY:-python}"
mkdir -p "$out"
echo "cores $(nproc); $(grep -m1 'model name' /proc/cpuinfo); load $(cut -d' ' -f1-3 /proc/loadavg)"
if [ "$order" = main-first ]; then trees="main new"; else trees="new main"; fi
for t in $trees; do
  if [ "$t" = main ]; then src="$main_src"; else src="$new_src"; fi
  PYTHONPATH="$src:$here" "$py" "$here/beforeafter2.py" "$t" mix 22 5 "$out/$t.sha" 2>&1 | tail -n 1
done
port=7851
for t in $trees; do
  if [ "$t" = main ]; then src="$main_src"; else src="$new_src"; fi
  printf '%s ' "$t"
  "$py" "$here/gateway_probe.py" "$src" "$out/gw-$t" "$port" 2>&1 | tail -n 1
  port=$((port + 1))
done
echo "in-process outputs equal: $(cmp -s "$out/main.sha" "$out/new.sha" && echo yes || echo no)"
