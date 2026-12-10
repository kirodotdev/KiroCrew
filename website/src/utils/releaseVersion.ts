/**
 * Order two Kiro Crew version strings, and fold one onto its release.
 *
 * ## Why not reuse `changelog.py`'s folding
 *
 * `base_version()` folds every prerelease onto its release: `0.2.0rc8` and
 * `0.2.0rc9` are both `0.2.0`. That is right for the Releases ARCHIVE, which
 * lists one row per release, and wrong for ordering, where an insider build
 * stepping from rc8 to rc9 is a real version change. So this
 * compares versions WHOLE — release core first, then the prerelease tail — and
 * folds nothing.
 *
 * ## Shapes it has to order
 *
 * Every spelling the release pipeline emits, and nothing invented here:
 *
 *   0.6.0                          stable tag and wheel
 *   0.6.0-rc.2 / -insider.4        prerelease tag, desktop build
 *   0.6.0-nightly.20260806t065257  nightly desktop stamp
 *   0.6.0rc4                       any prerelease tag's WHEEL version
 *   0.6.0.dev20260806065257        nightly wheel
 *   ...+local                      a build/local segment on any of the above
 */

import type { StatusData } from '../types'

/** Is `version` known to be below the minimum version `floor`? Unorderable
 *  versions and an absent floor read as not below. */
function belowFloor(version: string, floor: string): boolean {
  return !!floor && compareVersions(version, floor) === -1
}

/** Does a container need a newer image that it can pull? Only with an image that
 *  reaches the minimum version. The backend leaves `update_available` null for
 *  that case, so this is what lights the update pill and the Settings dot. */
export function containerImageUpdateDue(s?: Pick<StatusData, 'update_required' | 'update_image_version' | 'update_image_command' | 'update_min_version'> | null): boolean {
  return s?.update_required === true && !!s.update_image_version && !!s.update_image_command
    && !belowFloor(s.update_image_version, s.update_min_version || '')
}

/** A version split into its numeric release core and its prerelease tail. */
type Parsed = {
  /** `[0, 6, 0]` for every spelling of 0.6.0. */
  core: number[]
  /** The prerelease tail, normalised: `-rc.2`, `rc2` and `.rc2` all give `rc2`. */
  tail: string
}

/** Leading numeric core: `0.6.0` out of `0.6.0-rc.2`, `0.6.0rc2`, `0.6.0.dev1`. */
const CORE_RE = /^[0-9]+(?:\.[0-9]+)*/

/** At most the first three numeric segments: the release, without a build number. */
const RELEASE_CORE_RE = /^[0-9]+(?:\.[0-9]+){0,2}/

/**
 * Parse *version*, or return `null` when it carries no numeric core at all.
 *
 * `null` is the caller's signal that the two sides cannot be ordered.
 */
function parse(version: string): Parsed | null {
  // A build/local segment identifies a build, not a version, and SemVer says it
  // takes no part in ordering. Dropped before anything else so `0.6.0+abc` and
  // `0.6.0` compare EQUAL instead of the local segment reading as a tail.
  const bare = version.trim().replace(/\+.*$/, '')
  const core = CORE_RE.exec(bare)
  if (!core) return null
  return {
    core: core[0].split('.').map(Number),
    // The separator is not information: the same prerelease is spelled `-rc.2`
    // by the tag and `rc2` by the wheel. Strip the leading separator and the
    // dots so both normalise to `rc2` and never order against each other.
    tail: bare.slice(core[0].length).replace(/^[-.]/, '').replace(/\./g, ''),
  }
}

/** Split a tail into digit / non-digit runs, for a natural-order comparison. */
const chunks = (tail: string): string[] => tail.match(/[0-9]+|[^0-9]+/g) ?? []

/**
 * Compare two prerelease tails so `rc9 < rc10` (a plain string compare says the
 * opposite, and an insider line reaching double digits is not hypothetical).
 *
 * Digit runs compare numerically, letter runs lexically. A tail that is a strict
 * prefix of the other sorts lower, which puts `rc` below `rc2`.
 */
function compareTails(a: string, b: string): number {
  const left = chunks(a)
  const right = chunks(b)
  for (let i = 0; i < Math.max(left.length, right.length); i++) {
    const l = left[i]
    const r = right[i]
    if (l === undefined) return -1
    if (r === undefined) return 1
    const numeric = /^[0-9]/.test(l) && /^[0-9]/.test(r)
    if (numeric) {
      if (Number(l) !== Number(r)) return Number(l) < Number(r) ? -1 : 1
    } else if (l !== r) {
      return l < r ? -1 : 1
    }
  }
  return 0
}

/**
 * Return `-1 | 0 | 1` for `a` against `b`, or `null` when either is unorderable.
 *
 * Cores are compared segment by segment with the shorter side zero-padded, so
 * `0.6` and `0.6.0` are EQUAL while `0.10.0` outranks `0.9.0`. On an equal core a
 * release outranks every prerelease of itself, per SemVer.
 */
export function compareVersions(a: string, b: string): number | null {
  const left = parse(a)
  const right = parse(b)
  if (!left || !right) return null
  const width = Math.max(left.core.length, right.core.length)
  for (let i = 0; i < width; i++) {
    const l = left.core[i] ?? 0
    const r = right.core[i] ?? 0
    if (l !== r) return l < r ? -1 : 1
  }
  if (left.tail === right.tail) return 0
  // An absent tail is the release itself, which ships after any draft of it.
  if (!left.tail) return 1
  if (!right.tail) return -1
  return compareTails(left.tail, right.tail)
}

/**
 * The release *version* belongs to, with every prerelease, dev and build suffix
 * dropped: `0.8.0-insider.1`, `0.8.0rc4`, `0.8.0.dev20260806` and `0.8.0+abc`
 * all give `0.8.0`. A numeric segment past the third (`0.7.1.5`) is a build
 * number within the release, so it folds too: `0.7.1.5` gives `0.7.1`. Returns
 * `null` when there is no numeric core.
 *
 * This is the folding `compareVersions` deliberately refuses, used for the one
 * question that wants it: "are these notes about the release I am running?".
 * A whole-version comparison cannot answer it: `0.8.0-insider.1` sorts below
 * `0.8.0` and above `0.7.1`, yet only one of those is the release it belongs to.
 */
export function baseRelease(version: string): string | null {
  return RELEASE_CORE_RE.exec(version.trim().replace(/\+.*$/, ''))?.[0] ?? null
}
