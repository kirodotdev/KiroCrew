/**
 * fuzzyMatch — a small, dependency-free scored fuzzy matcher for the
 * Search Everywhere command palette.
 *
 * Given a `query` and a `candidate`, it returns a {@link FuzzyMatchResult}
 * `{ score, indices }` where `indices` are the positions in `candidate` that
 * matched query characters — providers use these to render highlight marks
 * (as React nodes, never HTML strings; see the `frontend-security` lint rule).
 *
 * The result shape mirrors Codex's `codex_file_search` output (a numeric score
 * plus highlight indices) so palette providers can sort and highlight uniformly.
 *
 * Contract:
 *  - Non-empty query that is NOT a subsequence of candidate → `null`
 *    (providers filter these out).
 *  - Empty/whitespace-only query → neutral `{ score: 0, indices: [] }`
 *    so providers can fall back to showing recents.
 *  - Otherwise → `{ score > 0, indices }`, with exact matches scoring highest.
 *
 * Matching is case-insensitive; scoring rewards first-character matches,
 * word-boundary and camelCase boundaries, and consecutive runs, while
 * penalizing leading and interior gaps.
 */

import { compareText } from '../i18n/format'

export interface FuzzyMatchResult {
  /** Higher is a better match. Exact (case-insensitive) equality scores highest. */
  score: number;
  /** Indices into `candidate` of matched characters, ascending. For highlighting. */
  indices: number[];
}

// Scoring weights. Tuned so exact > prefix > word-boundary subsequence > scattered.
const SCORE_PER_MATCH = 16;
const BONUS_FIRST_CHAR = 12; // matched candidate index 0
const BONUS_BOUNDARY = 8; // char after a separator (space - _ / . : etc.)
const BONUS_CAMEL = 7; // lower→Upper transition (camelCase word start)
const BONUS_CONSECUTIVE = 8; // directly follows the previously matched char
const PENALTY_LEADING_GAP = 3; // per char before the first match (capped)
const MAX_LEADING_PENALTY = 9;
const PENALTY_GAP = 1; // per skipped char between two matches (capped)
const MAX_GAP_PENALTY = 5;
const BONUS_EXACT = 100; // candidate equals query (case-insensitive)
const BONUS_PREFIX = 20; // candidate starts with query (case-insensitive)
const COVERAGE_WEIGHT = 20; // * (matchedLen / candidateLen)

const SEPARATORS = new Set([' ', '-', '_', '/', '.', ':', '\\', '|', '\t']);

/**
 * `text` folded for matching, with the original range each folded unit came
 * from. Each grapheme cluster (a base character plus its combining marks, a
 * half-width kana plus its voicing mark, a Hangul syllable's jamo) is NFKC
 * normalized, so full-width forms and composed or decomposed spellings agree,
 * then loses its accents (`é` and `e` + U+0301 both fold to `e`). Lower-casing
 * can change the length (`İ` becomes two units), so a position in the folded
 * text is not a position in `text`. `from[k]`/`to[k]` give the original range
 * of folded unit `k`.
 */
interface Folded {
  text: string;
  from: number[];
  to: number[];
}

// Firefox before 125 has no `Intl.Segmenter`; this module is imported by the
// first screen, so a missing API must not throw. shortcut: the fallback keeps
// a base letter with its combining marks but not a half-width kana's voicing
// mark or a Hangul syllable's jamo, upgrade when the supported floor has it.
const GRAPHEMES = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null
// Accents and other marks of the Combining Diacritical Marks block. A kana's
// voicing mark (U+3099) is not in it, so `ガ` and `カ` stay different letters.
const ACCENTS = /[\u0300-\u036f]/g
const MARK_CLUSTER = /\P{M}\p{M}*|\p{M}+/gu

function* clusters(text: string): Iterable<{ segment: string; index: number }> {
  if (GRAPHEMES) {
    yield* GRAPHEMES.segment(text)
    return
  }
  for (const m of text.matchAll(MARK_CLUSTER)) yield { segment: m[0], index: m.index ?? 0 }
}

function fold(text: string): Folded {
  // NFKC per cluster, remembering where each unit came from.
  let composed = ''
  const origin: Array<[number, number]> = []
  for (const { segment, index } of clusters(text)) {
    const piece = segment.normalize('NFKC').normalize('NFD').replace(ACCENTS, '').normalize('NFC')
    for (let k = 0; k < piece.length; k++) origin.push([index, index + segment.length])
    composed += piece
  }
  // Lower-case the whole string, so a letter's form can follow its neighbours
  // (a Greek capital sigma ends a word as `ς`). Each code point lower-cases to
  // the same number of units it does alone, which keeps the origins aligned.
  const lowered = composed.toLowerCase()
  const from: number[] = []
  const to: number[] = []
  let at = 0
  for (const ch of composed) {
    const units = ch.toLowerCase().length
    for (let k = 0; k < units; k++) {
      from.push(origin[at][0])
      to.push(origin[at][1])
    }
    at += ch.length
  }
  return { text: lowered, from, to }
}

/** Original indices covered by the folded units `[first, last]`, ascending. */
function originalIndices(f: Folded, first: number, last: number): number[] {
  const out: number[] = []
  for (let k = first; k <= last; k++) {
    for (let i = Math.max(f.from[k], out.length ? out[out.length - 1] + 1 : 0); i < f.to[k]; i++) {
      out.push(i)
    }
  }
  return out
}

function isUpper(ch: string): boolean {
  return ch >= 'A' && ch <= 'Z';
}

function isLower(ch: string): boolean {
  return ch >= 'a' && ch <= 'z';
}

/**
 * Score a single fuzzy match between `query` and `candidate`.
 *
 * @returns A {@link FuzzyMatchResult} on match (or empty query), or `null` when
 *          a non-empty query is not a subsequence of `candidate`.
 */
export function fuzzyMatch(query: string, candidate: string): FuzzyMatchResult | null {
  const q = query.trim();

  // Empty query → neutral result; providers use this to show recents.
  if (q.length === 0) {
    return { score: 0, indices: [] };
  }

  if (candidate.length === 0) {
    return null;
  }

  const qLower = fold(q).text;
  const folded = fold(candidate);
  const cLower = folded.text;

  // A query or title made only of accents folds to nothing (or to a space):
  // nothing to match on, so it matches nothing, as before folding.
  if (qLower.trim().length === 0 || cLower.length === 0) {
    return null;
  }

  // Greedy left-to-right subsequence scan over the candidate.
  const indices: number[] = [];
  let qi = 0;
  let score = 0;
  let prevMatchIdx = -1;

  for (let ci = 0; ci < cLower.length && qi < qLower.length; ci++) {
    if (cLower[ci] !== qLower[qi]) {
      continue;
    }

    // This candidate char matches the current query char.
    let charScore = SCORE_PER_MATCH;

    const prevChar = ci > 0 ? candidate[folded.from[ci - 1]] : '';
    const curChar = candidate[folded.from[ci]];

    if (ci === 0) {
      charScore += BONUS_FIRST_CHAR;
    } else if (SEPARATORS.has(prevChar)) {
      charScore += BONUS_BOUNDARY;
    } else if (isLower(prevChar) && isUpper(curChar)) {
      charScore += BONUS_CAMEL;
    }

    if (prevMatchIdx >= 0) {
      if (ci === prevMatchIdx + 1) {
        charScore += BONUS_CONSECUTIVE;
      } else {
        const gap = ci - prevMatchIdx - 1;
        charScore -= Math.min(gap * PENALTY_GAP, MAX_GAP_PENALTY);
      }
    } else {
      // Leading gap before the very first matched char.
      charScore -= Math.min(ci * PENALTY_LEADING_GAP, MAX_LEADING_PENALTY);
    }

    score += charScore;
    indices.push(...originalIndices(folded, ci, ci).filter((i) => i > (indices[indices.length - 1] ?? -1)));
    prevMatchIdx = ci;
    qi++;
  }

  // Not all query chars were consumed → not a subsequence → no match.
  if (qi < qLower.length) {
    return null;
  }

  // Whole-match bonuses.
  if (cLower === qLower) {
    score += BONUS_EXACT;
  } else if (cLower.startsWith(qLower)) {
    score += BONUS_PREFIX;
  }

  // Reward tighter candidates (a full short match beats a sparse long one).
  score += Math.round((COVERAGE_WEIGHT * qLower.length) / cLower.length);

  // Guarantee a positive score for any genuine match.
  if (score < 1) {
    score = 1;
  }

  return { score, indices };
}

/** Minimal shape consumed by {@link compareByScoreThenName}. */
export interface ScoredNamed {
  score: number;
  name: string;
}

/**
 * Sort comparator: score descending, then name ascending (case-insensitive,
 * locale-aware). Stable tie-break keeps palette ordering deterministic.
 *
 * Usage: `results.sort(compareByScoreThenName)`.
 */
export function compareByScoreThenName(a: ScoredNamed, b: ScoredNamed): number {
  if (b.score !== a.score) {
    return b.score - a.score;
  }
  return compareText(a.name, b.name);
}

/**
 * Comparator factory for arbitrary item shapes — supply accessors for the
 * score and the display name. Same ordering as {@link compareByScoreThenName}.
 */
export function makeScoreThenNameComparator<T>(
  getScore: (item: T) => number,
  getName: (item: T) => string,
): (a: T, b: T) => number {
  return (a, b) => {
    const sa = getScore(a);
    const sb = getScore(b);
    if (sb !== sa) {
      return sb - sa;
    }
    return compareText(getName(a), getName(b));
  };
}

/**
 * Whether *text* holds *query* as a substring once both are folded the way
 * {@link fuzzyMatch} folds them (spelling forms, accents, case). For the plain
 * "contains" filters, so a box finds what the palette and the highlight find.
 * A query that folds to nothing holds nothing.
 */
export function includesFolded(text: string, query: string): boolean {
  const needle = fold(query).text
  return needle.trim() !== '' && fold(text).text.includes(needle)
}

/**
 * Contiguous indices of the (case-insensitive) *query* within *text*, for
 * highlighting an exact matched term (e.g. inside a content-search snippet).
 * Empty when the query is blank or absent from the text. Complements
 * {@link fuzzyMatch}, which scores scattered subsequence matches — snippet
 * highlighting wants the literal substring only.
 */
export function substringIndices(query: string, text: string): number[] {
  const q = query.trim()
  if (!q) return []
  const needle = fold(q).text
  const hay = fold(text)
  const i = needle ? hay.text.indexOf(needle) : -1
  if (i < 0) return []
  return originalIndices(hay, i, i + needle.length - 1)
}

/** *marks* as ranges of a *length*-character text: pairs of whole numbers in order, each inside the text.
 *  A pair the page cannot slice (a gateway that sent something else) is left out, not guessed at. */
export function usableMarks(marks: ReadonlyArray<unknown>, length: number): Array<[number, number]> {
  const out: Array<[number, number]> = []
  let pos = 0
  for (const pair of marks) {
    if (!Array.isArray(pair)) continue
    const [start, end] = pair
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < pos || end <= start || end > length) continue
    out.push([start, end])
    pos = end
  }
  return out
}

/**
 * Indices of a search snippet to highlight. *marks* are the gateway's own `[start, end]`
 * spans of *text* (it read the query with the search's fold and operators, which a page
 * cannot redo: `--force` is literal text, `strasse` matches `Straße`, two words match
 * apart); a span the page cannot slice is skipped. Without marks (an older gateway, a
 * peer's row) it is the literal {@link substringIndices} of the whole query.
 */
export function snippetIndices(query: string, text: string, marks?: ReadonlyArray<readonly [number, number]>): number[] {
  if (!marks) return substringIndices(query, text)
  return usableMarks(marks, text.length).flatMap(([start, end]) => Array.from({ length: end - start }, (_, k) => start + k))
}
