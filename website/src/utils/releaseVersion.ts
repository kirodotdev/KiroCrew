/**
 * Order two Kiro Crew version strings, so the shell can tell which changelog
 * sections belong to the build the reader is actually running.
 *
 * ## Why the dashboard needs this at all
 *
 * The post-upgrade changelog modal used to slice `CHANGELOG.md` from the TOP of
 * the file down to the heading equal to the last-seen version. Both halves of
 * that rule fail on the shape `main` actually has:
 *
 *   * there was no UPPER bound, so the newest section in the file was shown
 *     whether or not the running build contains it; and
 *   * the lower bound was raw string equality against the last-seen version, so
 *     a last-seen version with no section of its own (which is every build
 *     between two releases) matched nothing and the loop ran to end-of-file.
 *
 * Together they produced the reported defect: a build running 0.6.0 opened a
 * modal titled `v0.6.0` whose "What's new" body was headed `[0.4.0]` — the last
 * RELEASED line — and invited the reader to update to it. `main` is bumped a
 * minor ahead of the released line on purpose, and a release's notes are written
 * when that release ships, so "the newest section in the file" is routinely
 * older than the running build and is never a safe thing to show.
 *
 * ## Why not reuse `changelog.py`'s folding
 *
 * `base_version()` folds every prerelease onto its release: `0.2.0rc8` and
 * `0.2.0rc9` are both `0.2.0`. That is right for the Releases ARCHIVE, which
 * lists one row per release, and wrong here, where an insider build stepping
 * from rc8 to rc9 is exactly a version change with notes to show. So this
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
export function belowFloor(version: string, floor: string): boolean {
  return !!floor && compareVersions(version, floor) === -1
}

/** Is a container's required prompt due? Only with an image that can be pulled
 *  and reaches the minimum version. The one rule that mounts that prompt and
 *  holds the desktop app's "Update ready" dialog behind it. */
export function containerImagePromptDue(s?: Pick<StatusData, 'update_required' | 'update_image_version' | 'update_image_command' | 'update_min_version'> | null): boolean {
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
 * `null` is the caller's signal that the two sides cannot be ordered, and every
 * caller here treats that as "do not show this section" rather than guessing —
 * showing notes we cannot place is the defect being fixed.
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

/** True when `a` and `b` share the same numeric release core (`0.8.0` vs `0.8.0-insider.1`). */
function sameReleaseCore(a: Parsed, b: Parsed): boolean {
  const width = Math.max(a.core.length, b.core.length)
  for (let i = 0; i < width; i++) {
    if ((a.core[i] ?? 0) !== (b.core[i] ?? 0)) return false
  }
  return true
}

/**
 * True when a changelog section for *section* describes something this build has
 * and the reader has not been shown: `lastSeen < section <= running`.
 *
 * Both bounds matter and for different reasons. The upper one keeps a release
 * newer than the running build out — that is the reported defect, where `main`'s
 * dev build was shown the last released line's notes. The lower one is what makes
 * the modal a diff rather than an archive.
 *
 * ## The prerelease-of-its-own-release case
 *
 * `compareVersions` follows SemVer: a release outranks every prerelease of
 * itself, so `compareVersions('0.8.0', '0.8.0-insider.1') === 1`. A strict
 * `section <= running` upper bound therefore SUPPRESSES the `[0.8.0]` section on
 * a `0.8.0-insider.1` build — the notes for the very release the reader is on —
 * and the newest section that qualifies is `[0.7.1]` instead. That is the
 * reported defect (an insider stepping 0.7.x -> 0.8.0-insider.N sees the 0.7.x
 * notes front-and-center, 0.8.0 hidden below the fold).
 *
 * The fix relaxes the upper bound for EXACTLY that case: a RELEASE section (no
 * prerelease tail) whose core equals the running build's core is in-build even
 * though it outranks the running prerelease. It does NOT admit anything newer
 * than the build: `[0.9.0]` on `0.8.0-insider.1` differs in core, and
 * `[0.8.0-insider.3]` on `0.8.0-insider.1` carries a tail, so for both
 * `section <= running` still governs and still excludes them.
 *
 * The lower bound gets the matching treatment. `[0.8.0]` also outranks every
 * `0.8.0-*` the reader was on before, so without it the same release notes
 * would re-open on each prerelease step (insider.1 -> .2 -> .3). A section
 * admitted through the relaxation is therefore new only when `lastSeen` sits on
 * an EARLIER core: the release line's notes open once, on the step into it.
 *
 * Returns false whenever a comparison is unorderable, so a version spelling
 * nobody anticipated shows NO notes instead of the wrong ones.
 */
export function isNewSection(section: string, lastSeen: string, running: string): boolean {
  const parsedSection = parse(section)
  const parsedRunning = parse(running)
  if (!parsedSection || !parsedRunning) return false
  const withinBuild = compareVersions(section, running)
  if (withinBuild === null) return false
  // Upper bound: the section is at or below the running build, OR it is the
  // release (no tail) of the very line the running build is a prerelease of.
  const ownRelease = withinBuild > 0 && parsedSection.tail === '' && sameReleaseCore(parsedSection, parsedRunning)
  if (withinBuild > 0 && !ownRelease) return false
  const afterSeen = compareVersions(section, lastSeen)
  if (afterSeen === null || afterSeen <= 0) return false
  // Lower bound, for the relaxed case: a reader already on this line has had
  // the release's notes; only a step in from an earlier core opens them.
  if (ownRelease) {
    const parsedSeen = parse(lastSeen)
    return !!parsedSeen && !sameReleaseCore(parsedSection, parsedSeen)
  }
  return true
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

/**
 * Whether the build staged beside the gateway (`update_restart_ready_version`)
 * stands in for `offered`, so a restart replaces the offer's install action:
 * exactly when the two are the same version (`compareVersions` reads the tag
 * and wheel spellings of one build as equal).
 *
 * Equality is the whole rule. Every writer of the note records the version that
 * was on offer, so within a lane a staged build is never newer than that lane's
 * offer; and across lanes a newer staged build is the one case that must NOT
 * read as installed (an insider build staged, then Stable picked with an older
 * offer: a restart would start the insider build and skip the switch). An older
 * staged build leaves the offer installable, since a restart would start the
 * older one. Unorderable staged versions never consume the offer. The About
 * card's `useInstalledAndWaiting` answers the same question on the same frame
 * with `staged === offered`: both strings there are the gateway's own raw
 * spelling, so the two agree.
 */
export function stagedConsumesOffer(staged: string, offered: string): boolean {
  return compareVersions(staged, offered) === 0
}

/**
 * True when the newest changelog section being shown is NOT the running build's
 * own release, i.e. the reader is looking at an earlier release's notes because
 * this one's have not been written yet. Unorderable input answers false: the
 * notice is a claim, and it is not made about versions nobody can place.
 */
export function notesPredateRunningRelease(newestShown: string, running: string): boolean {
  const shown = baseRelease(newestShown)
  const release = baseRelease(running)
  if (!shown || !release) return false
  const order = compareVersions(shown, release)
  return order !== null && order < 0
}
