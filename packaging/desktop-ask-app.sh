# shellcheck shell=bash
# No build runs this file now (docs/build/desktop-app.md); it stays for the day a
# person can choose the app.
#
# The Ask app (website/electron/native/ask-app/): the small Mac app a person
# clicks to show the desktop agent's panel. electron-builder's beforePack hook
# (website/electron/scripts/ask-app-stage.js) runs this file as a script, which
# stages it at the start of every macOS pack; mac.extraFiles then copies the
# staged bundle into the app's Contents/Applications.
# Every command checks its own status; nothing here relies on errexit.

# build_ask_app SOURCE_DIR OUT_DIR APP_ID DISPLAY_NAME VERSION MIN_MACOS ICON
#
# Compile main.m as one universal Mach-O (arm64 and x86_64, Foundation and
# AppKit only) and stage "Ask <DISPLAY_NAME>.app" as the only entry of
# OUT_DIR, which it empties first so another channel's bundle never ships.
# The Info.plist is stamped with the id APP_ID plus ".ask", the containing
# app's id APP_ID (AskContainerBundleIdentifier, which main.m reads instead of
# the outer bundle's Info.plist), the name and display name
# "Ask <DISPLAY_NAME>", VERSION and MIN_MACOS; ICON becomes its icon. Prints
# the staged bundle's path.
build_ask_app() {
  local src="$1" out="$2" app_id="$3" display_name="$4" version="$5" min_macos="$6" icon="$7"
  local name="Ask ${display_name}"
  local bundle="${out}/${name}.app"
  local plist="${bundle}/Contents/Info.plist"
  if [ -z "$app_id" ] || [ -z "$display_name" ] || [ -z "$version" ] || [ -z "$min_macos" ]; then
    echo "ERROR: build_ask_app needs an app id, a display name, a version and a minimum macOS version" >&2
    return 1
  fi
  [ -f "$icon" ] || { echo "ERROR: Ask app icon not found: $icon" >&2; return 1; }
  rm -rf "$out" || return 1
  mkdir -p "${bundle}/Contents/MacOS" "${bundle}/Contents/Resources" || return 1
  clang -O2 -fobjc-arc -arch arm64 -arch x86_64 "-mmacosx-version-min=${min_macos}" \
    -framework Foundation -framework AppKit \
    -o "${bundle}/Contents/MacOS/Ask" "${src}/main.m" || return 1
  cp "${src}/Info.plist" "$plist" || return 1
  plutil -replace CFBundleIdentifier -string "${app_id}.ask" "$plist" &&
    plutil -replace AskContainerBundleIdentifier -string "$app_id" "$plist" &&
    plutil -replace CFBundleName -string "$name" "$plist" &&
    plutil -replace CFBundleDisplayName -string "$name" "$plist" &&
    plutil -replace CFBundleShortVersionString -string "$version" "$plist" &&
    plutil -replace CFBundleVersion -string "$version" "$plist" &&
    plutil -replace LSMinimumSystemVersion -string "$min_macos" "$plist" &&
    plutil -lint -s "$plist" || return 1
  cp "$icon" "${bundle}/Contents/Resources/AppIcon.icns" || return 1
  printf '%s\n' "$bundle"
}

# check_ask_app_symbols BINARY ALLOWLIST
#
# Refuse an Ask app executable that imports a symbol ALLOWLIST does not name,
# in either architecture. The Ask app only hides itself, hands activation back,
# watches its containing app's pid and opens kirocrew:// links, so it must never
# link an accessibility (AX*), screen capture
# (CGWindowList*, CGDisplay*), permission (CGRequest*, CGPreflight*), camera
# (AVCapture*) or process-spawn (posix_spawn, exec*, fork, system, NSTask) API;
# an exact allowlist refuses those and anything else new. ALLOWLIST
# (native/ask-app/allowed-symbols.txt) holds one symbol per line, nothing else:
# when main.m changes on purpose, regenerate it from a build at MIN_MACOS 12.0,
# the floor stage_ask_app builds at, with
#   { nm -u -arch arm64 Ask; nm -u -arch x86_64 Ask; } | awk 'NF' | LC_ALL=C sort -u
# and review every added line.
# website/electron/test/ask-app-packaging.test.js checks the file names none of
# the refused families.
check_ask_app_symbols() {
  local binary="$1" allowlist="$2" arch symbols unexpected grep_rc
  [ -f "$allowlist" ] || { echo "ERROR: Ask app symbol allowlist not found: $allowlist" >&2; return 1; }
  for arch in arm64 x86_64; do
    symbols="$(nm -u -arch "$arch" "$binary")" &&
      symbols="$(printf '%s\n' "$symbols" | awk 'NF')" || {
      echo "ERROR: cannot read the $arch symbols of $binary" >&2
      return 1
    }
    # grep exits 1 when every symbol is allowed and 2 or more when it cannot
    # check, which must fail the gate rather than read as nothing left over.
    # Each status is read here, not through errexit or pipefail, so a caller
    # with neither gets the same answer.
    grep_rc=0
    unexpected="$(printf '%s\n' "$symbols" | grep -vxF -f "$allowlist")" || grep_rc=$?
    if [ "$grep_rc" -gt 1 ]; then
      echo "ERROR: cannot check the $arch symbols of $binary against $allowlist (grep exit $grep_rc)" >&2
      return 1
    fi
    if [ -n "$unexpected" ]; then
      echo "ERROR: the Ask app ($arch) imports symbols $allowlist does not allow:" >&2
      printf '%s\n' "$unexpected" >&2
      return 1
    fi
  done
}

# stage_ask_app ELECTRON_DIR APP_ID DISPLAY_NAME ICON VERSION: build the Ask
# app for the containing app with bundle id APP_ID, display name DISPLAY_NAME
# and icon file ICON at VERSION, check its symbols, and stage it where
# package.json's mac.extraFiles takes it from
# (ELECTRON_DIR/native/ask-app/build/app.noindex). Spotlight skips a folder
# whose name ends in .noindex, so LaunchServices never registers the staged
# bundle as a second app with the Ask id. The beforePack hook passes the
# values electron-builder uses for this pack, its -c overrides included. The
# Ask app is built and stamped at its own floor, macOS 12.0, the one
# allowed-symbols.txt is generated at.
stage_ask_app() {
  local electron_dir="$1" app_id="$2" display_name="$3" icon="$4" version="$5"
  local min_macos=12.0 bundle
  bundle="$(build_ask_app "$electron_dir/native/ask-app" "$electron_dir/native/ask-app/build/app.noindex" \
    "$app_id" "$display_name" "$version" "$min_macos" "$icon")" || return 1
  check_ask_app_symbols "$bundle/Contents/MacOS/Ask" \
    "$electron_dir/native/ask-app/allowed-symbols.txt" || return 1
  printf '%s\n' "$bundle"
}

# Run as a script, as the beforePack hook runs it: stage the Ask app.
if [ "${BASH_SOURCE[0]-}" = "$0" ]; then
  set -euo pipefail
  stage_ask_app "$@"
fi
