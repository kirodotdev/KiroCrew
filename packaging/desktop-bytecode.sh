# shellcheck shell=bash
# What packaging/build-desktop.sh does to the files of an installed backend tree.
# Sourced by that script, which owns the globals these read: ROOT, OS and log. The job that
# installs the Windows app on a pull request (.github/workflows/build.yml) sources it too, so
# that it installs a tree finished by the same steps.

# Coverage gate: every .py under a tree must ship with a bytecode cache, so a
# tree that shipped without caches cannot silently make every launch want to
# write. A handful of unimportable vendored samples is tolerated; a wholesale
# miss means the compile step did not run.
#   $1 = backend tree   $2 = directory to check   $3 = directory below $2 to
#        skip because a narrower gate owns it ("" = none)
bytecode_coverage_gate() {
  "$1/bin/python3.12" -s - "$2" "$3" <<'COVERAGE'
import os, sys
root, skip = sys.argv[1], sys.argv[2]
missing = []
for dirpath, dirnames, filenames in os.walk(root):
    if os.path.basename(dirpath) == "__pycache__":
        continue
    if skip:
        dirnames[:] = [d for d in dirnames if os.path.join(dirpath, d) != skip]
    cache = os.path.join(dirpath, "__pycache__")
    for name in filenames:
        if not name.endswith(".py"):
            continue
        stem = name[:-3]
        if not any(
            f.startswith(stem + ".") and f.endswith(".pyc")
            for f in (os.listdir(cache) if os.path.isdir(cache) else ())
        ):
            missing.append(os.path.join(dirpath, name))
if missing:
    print(f"    {len(missing)} module(s) shipped without a bytecode cache", file=sys.stderr)
    for path in missing[:10]:
        print(f"      {os.path.relpath(path, root)}", file=sys.stderr)
    if len(missing) > 50:
        print("ERROR: bytecode coverage is too low to forbid runtime writes", file=sys.stderr)
        raise SystemExit(1)
COVERAGE
}

# macOS: ship checked-hash bytecode for the standard library, the kiro_crew
# package and the traced startup closure of its dependencies, and bar the
# bundled interpreter from writing any other.
#   $1 = built backend tree
#
# Why not the whole tree: the signing service reads every file in the app on
# every request (unpack, seal, repack), and its task time follows the size of
# that tree rather than the length of the signing manifest. A cache for every
# module is 37% of the universal app's entries (35.6k of 97.1k in
# 0.12.1-rc.3, about 17.8k per backend); what this ships is about a quarter of
# that.
#
# Any other module is compiled in memory and leaves no file behind,
# because no interpreter running from this tree may write bytecode. Two
# mechanisms make that hold for every process, and each covers what the other
# cannot reach:
#   - precompile_windows.py --ban-bytecode-writes drops a .pth into
#     site-packages that sets sys.dont_write_bytecode. The desktop shell's
#     PYTHONDONTWRITEBYTECODE (website/electron/gateway-env.js) reaches only the
#     gateway's own process tree; the agent runtime starts the MCP stubs and
#     bridges with this interpreter and the Python variables stripped, and
#     `kirocrew` run from a terminal never had them. `site` runs the .pth in
#     every one of those.
#   - The standard library is compiled whole. A child started with -I -S (the
#     sandbox launchers, the rlimit shim, the subprocess pool) skips both the
#     environment and site, so no .pth runs; it can import only the standard
#     library, and every module there already has a cache. The same holds for
#     the few imports that run before site does.
#
# The traced entry points are the gateway import (what Windows traces), the
# CLI, the MCP gateway daemon and stub, and every stdio MCP server the gateway
# can start, each of which would otherwise compile its imports in memory on
# every spawn. kiro_crew itself is compiled whole because a trace of an import
# misses what runs later: a measured gateway boot lazily imports about 450 of
# its modules, which cost about 0.7 s per start when compiled in memory.
# The Feishu SDK is not bundled; its on-demand install compiles its own caches
# (src/kiro_crew/sdk_extras.py).
precompile_macos_backend() {
  local out="$1" py sp module servers entry
  local -a trace=() whole=()
  py="$out/bin/python3.12"
  sp="$out/lib/python3.12/site-packages"
  servers="$(env PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONPATH= "$py" -s -P -c \
    'from kiro_crew.mcp_entry import SLIM_SERVERS; print("\n".join(m for m, _ in SLIM_SERVERS.values()))')"
  for module in kiro_crew.cli_server kiro_crew.cli kiro_crew.mcp_gateway.gatewayd \
      kiro_crew.mcp_gateway.stub kiro_crew.mcp_entry; do
    trace+=( --module "$module" )
  done
  while IFS= read -r module; do
    if [ -n "$module" ]; then trace+=( --module "$module" ); fi
  done <<< "$servers"

  log "Precompiling the macOS startup closure as checked-hash pycs ($(basename "$out"))…"
  env PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONPATH= \
    "$py" -s -P "$ROOT/packaging/precompile_windows.py" --root "$out" \
    --invalidation-mode checked-hash "${trace[@]}" --ban-bytecode-writes "$sp"

  # The standard library and the kiro_crew package, whole. `-q -f` and the
  # tolerated exit code as on the whole-tree path in build_backend; the coverage
  # gate below is what gates.
  for entry in "$out/lib/python3.12"/*; do
    [ "$entry" = "$sp" ] || whole+=( "$entry" )
  done
  whole+=( "$sp/kiro_crew" )
  log "Precompiling the standard library and kiro_crew as checked-hash pycs ($(basename "$out"))…"
  env PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONPATH= \
    "$py" -s -m compileall -q -f --invalidation-mode checked-hash "${whole[@]}" \
    || echo "    compileall reported errors (unimportable vendored samples are expected)"

  # Coverage gate, in three parts. A fresh process traces the closure again and
  # fails on any module without a valid checked-hash cache; the standard
  # library and kiro_crew must be covered whole; and an interpreter that never
  # saw PYTHONDONTWRITEBYTECODE must still refuse to write.
  env PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONPATH= \
    "$py" -s -P "$ROOT/packaging/precompile_windows.py" --root "$out" \
    --invalidation-mode checked-hash "${trace[@]}" --verify \
    || { echo "ERROR: the traced startup closure shipped without valid bytecode caches" >&2; exit 1; }
  bytecode_coverage_gate "$out" "$out/lib" "$sp"
  bytecode_coverage_gate "$out" "$sp/kiro_crew" ""
  env -u PYTHONDONTWRITEBYTECODE PYTHONNOUSERSITE=1 PYTHONPATH= "$py" -s -c \
    'import sys; raise SystemExit(0 if sys.dont_write_bytecode else 1)' \
    || { echo "ERROR: the bundled interpreter would write bytecode into the signed bundle" >&2; exit 1; }
}

# Every desktop backend: the gateway's boot image (kiro_crew.boot_image), one file with
# the modules a start loads. The builder starts the tree's own gateway once, offline, so it
# comes after every prune and stamp of the tree, and before signing: an installed app
# cannot write this file itself.
#   $1 = the tree's python   $2... = options for packaging/build_boot_image.py
build_boot_image() {
  local py="$1"
  shift
  log "Building the gateway's boot image…"
  env PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONPATH= \
    "$py" -s -P "$ROOT/packaging/build_boot_image.py" "$@" \
    || { echo "ERROR: the boot image was not built" >&2; exit 1; }
}

# Windows: delete what installed packages bring along that nothing here can read. A compiler
# would need the headers and import libraries of Python itself, which no bundle has, and no
# type checker ships. cffi reads its own headers when it writes C code. Then pywin32's
# sample programs.
#   $1 = site-packages
prune_unread_package_files() {
  find "$1" \( -path "$1/kiro_crew" -o -path "$1/cffi" \) -prune -o -type f \
    \( -name '*.h' -o -name '*.hpp' -o -name '*.c' -o -name '*.pyx' -o -name '*.pxd' \
    -o -name '*.pxi' -o -name '*.pyi' -o -name '*.lib' -o -name '*.proto' \) -exec rm -f {} +
  find "$1/win32" "$1/win32com" "$1/win32comext" "$1/pythonwin" "$1/isapi" \
    -type d \( -iname demos -o -name samples \) -prune -exec rm -rf {} + 2>/dev/null || true
}

# Windows: most Python modules go into two archives, because every single file of the app
# costs an install and an update time (kiro_crew.packed_modules).
#   $1 = built backend tree
pack_python_modules() {
  log "Packing the Python modules ($(basename "$1"))…"
  env PYTHONNOUSERSITE=1 PYTHONPATH= \
    "$1/python.exe" -B -I "$ROOT/packaging/pack_python_modules.py" --root "$1" \
    || { echo "ERROR: the Python modules were not packed" >&2; exit 1; }
}

# Windows: botocore's two thousand service descriptions go into one archive too. Before the
# precompiling, because the module that reads them changes.
#   $1 = built backend tree
pack_botocore_data() {
  log "Packing botocore's service descriptions ($(basename "$1"))…"
  env PYTHONNOUSERSITE=1 PYTHONPATH= \
    "$1/python.exe" -B -I "$ROOT/packaging/pack_botocore_data.py" --root "$1" \
    || { echo "ERROR: botocore's service descriptions were not packed" >&2; exit 1; }
}

# Remove the precompressed .br/.gz twins of the dashboard's hashed assets from a staged
# dist. They save transfer time over a tunnel, not on the localhost link the desktop app
# uses, and the server falls back to the plain file when a twin is missing
# (dist_file_response._open_variant). They are ~28 MiB per backend, the universal macOS zip
# holds two backends under a size gate, and 1,670 files cost every Windows install time.
#
# Windows keeps the .br of the scripts and styles the document names, which the window asks
# for first. The antivirus reads a script at its first open, and a compressed one it does
# not: without these the first start after an install is 0.5 s slower.
#   $1 = staged dashboard
drop_precompressed_dist() {
  local asset
  local -a first=()
  if [ "$OS" = "windows" ]; then
    while IFS= read -r asset; do
      first+=( ! -path "$1$asset.br" )
    done < <(grep -oE '/assets/[^"]+' "$1/index.html" | sort -u)
  fi
  find "$1/assets" -type f \( -name '*.br' -o -name '*.gz' \) \
    ${first[@]+"${first[@]}"} -delete
}

# Windows: every step between an installed tree and the one that ships.
#   $1 = backend tree, with the package, its dependencies and the launchers in place
finish_windows_backend() {
  local out="$1"
  log "Pruning bundle ($(basename "$out"))…"
  ( cd "$out"
    find . -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
    find Lib/site-packages -type d \( -name tests -o -name test \) -prune -exec rm -rf {} + 2>/dev/null || true
    rm -rf Lib/test Lib/idlelib Lib/tkinter Lib/turtledemo Lib/ensurepip Lib/lib2to3 \
           include libs tcl \
           Lib/site-packages/kiro_crew/_vendor/llama_cpp_libs/linux_aarch64 \
           Lib/site-packages/kiro_crew/_vendor/llama_cpp_libs/linux_aarch64_dotprod \
           Lib/site-packages/kiro_crew/_vendor/llama_cpp_libs/linux_x86_64 \
           Lib/site-packages/kiro_crew/_vendor/llama_cpp_libs/macos_arm64 \
           Lib/site-packages/kiro_crew/_vendor/llama_cpp_libs/macos_x86_64 \
           2>/dev/null || true
    rm -f DLLs/_tkinter.pyd DLLs/tcl*.dll DLLs/tk*.dll 2>/dev/null || true
    prune_unread_package_files Lib/site-packages )

  # The same notices as build_backend writes, after the prune for the same reason.
  "$out/python.exe" -B -I "$ROOT/packaging/python_notices.py" \
    --extra-licenses "$ROOT/packaging/python-licenses" --output "$out/THIRD-PARTY-NOTICES.txt"

  pack_botocore_data "$out"

  # Trace the real gateway import after the final prune and ship hash-based
  # (UNCHECKED) pycs for exactly that closure. Windows can consume these beside
  # the source without invalidating an Authenticode signature, avoiding the first
  # launch's thousand-file cache write while keeping unrelated modules out of the
  # bundle. Unchecked, not checked, and the difference is load-bearing: a
  # checked-hash pyc makes the loader read and hash each .py in ADDITION to the
  # .pyc, which measured 43.55 MB and 1639 extra cold file opens per boot -- a
  # median 12.5 s on a cold file cache. Both hash modes ignore mtime, which is
  # the property this needs; only the re-read is dropped. The POSIX trees
  # are checked-hash: a codesigned macOS bundle and a Linux package, neither of
  # which shows the symptom. The Feishu SDK is not in the bundle; its on-demand
  # install compiles its own caches (sdk_extras.py). The MCP stub is a second
  # root: the gateway closure never imports its modules, and on a per-machine
  # install the user cannot write a cache, so each stub start would compile them.
  log "Precompiling Windows gateway startup modules ($(basename "$out"))…"
  env PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONPATH= \
    "$out/python.exe" -s "$ROOT/packaging/precompile_windows.py" \
    --root "$out" --module kiro_crew.cli_server --module kiro_crew.mcp_gateway.stub
  pack_python_modules "$out"
  # From one offline start of the packed tree: one that does not start fails here.
  build_boot_image "$out/python.exe"

  # An update moves every installed file into %TEMP% first, and a file whose
  # moved path passes MAX_PATH abandons the update (the script states the
  # arithmetic). A cache written just above may be that deep, so
  # drop each over-budget cache (its module compiles from source instead) and
  # fail the build on any other over-budget file. -B: measuring writes nothing.
  log "Checking the Windows update path budget ($(basename "$out"))…"
  "$out/python.exe" -B -I "$ROOT/packaging/check_windows_path_budget.py" \
    --root "$out" --prefix 'resources\backend-dist\kirocrew-backend' --prune-caches \
    || { echo "ERROR: the backend payload has a path over the Windows update budget" >&2; exit 1; }
}
