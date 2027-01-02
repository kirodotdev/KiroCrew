#!/usr/bin/env bash
# The nested apps' own signature checks, sourced by sign.sh for the signed
# artifact it downloads.
#
# `codesign --verify --deep --strict` on the desktop app does not treat
# Contents/Applications as a place for nested code, so it passes an app whose
# nested Ask app is unsigned or carries entitlements. Each .app directly under
# Contents/Applications is therefore checked on its own. The local lane makes
# the same checks in website/electron/scripts/mac-sign.js.

# verify_nested_apps APP
#
# Refuse APP unless every .app directly under APP/Contents/Applications passes
# `codesign --verify --strict` and its signature holds no entitlement: none at
# all, or an empty dict (both lanes sign it with one). A signature whose
# entitlements cannot be read or converted is refused too. Returns 0 when
# there is no nested app.
verify_nested_apps() {
  local app="$1" nested entitlements converted
  local dir="${app}/Contents/Applications"
  [ -d "$dir" ] || return 0
  for nested in "$dir"/*.app; do
    [ -e "$nested" ] || continue
    codesign --verify --strict -vv "$nested" || {
      echo "ERROR: nested app fails codesign --verify --strict: ${nested}" >&2
      return 1
    }
    entitlements="$(codesign -d --entitlements - --xml "$nested")" || {
      echo "ERROR: cannot read the nested app's entitlements: ${nested}" >&2
      return 1
    }
    [ -z "$entitlements" ] && continue
    converted="$(printf '%s' "$entitlements" | plutil -convert json -o - -)" || {
      echo "ERROR: cannot parse the nested app's entitlements: ${nested}" >&2
      return 1
    }
    [ "$converted" = "{}" ] || {
      echo "ERROR: nested app carries entitlements ${converted}: ${nested}" >&2
      return 1
    }
  done
}

# assess_nested_apps APP
#
# `spctl --assess` for every .app directly under APP/Contents/Applications,
# as sign.sh assesses APP itself: a warning, never a failure, since the
# notarization ticket is not stapled yet when sign.sh runs.
assess_nested_apps() {
  local app="$1" nested
  local dir="${app}/Contents/Applications"
  [ -d "$dir" ] || return 0
  for nested in "$dir"/*.app; do
    [ -e "$nested" ] || continue
    spctl --assess --type execute -vv "$nested" || {
      echo "WARNING: spctl assessment failed for the nested app (notarization may not be stapled): ${nested}" >&2
    }
  done
}
