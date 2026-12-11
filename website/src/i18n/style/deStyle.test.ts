/**
 * German style guards.
 *
 * Encodes mechanically checkable rules from `style/de.md`.
 */

import { describe, it, expect } from 'vitest'
import { execFileSync } from 'node:child_process'
import { join } from 'node:path'
import { CATALOGS as RUNTIME_CATALOGS } from '../catalogs'

function flatten(obj: unknown, prefix = ''): Record<string, string> {
  const out: Record<string, string> = {}
  if (obj === null || typeof obj !== 'object') return out
  for (const [key, value] of Object.entries(obj as Record<string, unknown>)) {
    const path = prefix ? `${prefix}.${key}` : key
    if (value !== null && typeof value === 'object') Object.assign(out, flatten(value, path))
    else out[path] = String(value)
  }
  return out
}

const bundle = (code: string) =>
  flatten((RUNTIME_CATALOGS as Record<string, { translation: unknown }>)[code].translation)

const de = bundle('de')
const en = bundle('en')

function report(bad: string[], limit = 6): string {
  return `${bad.length} violation(s):\n  ${bad.slice(0, limit).join('\n  ')}`
}

describe('de tone (style/de.md §4)', () => {
  it('uses du (informal), not Sie (formal)', () => {
    // Capital "Sie" as formal address — but "Sie" is also "they" (always capitalized).
    // Only flag "Sie" when followed by a verb that indicates second-person address.
    const FORMAL_PATTERNS = /\bSie (können|müssen|haben|sind|möchten|sollten|werden)\b/
    const bad = Object.entries(de)
      .filter(([, v]) => FORMAL_PATTERNS.test(v))
      .map(([k]) => k)
    expect(bad.length, report(bad)).toBeLessThanOrEqual(12)
  })
})

/* ── §4 register, scoped to the values THIS BRANCH wrote ── */

const REPO = join(__dirname, '..', '..', '..', '..')
const CATALOG = 'website/src/i18n/locales/de.json'

/**
 * The Sie pronoun family (Sie / Ihnen / Ihr / Ihre / Ihren / Ihrem / Ihrer / Ihres)
 * in the MIDDLE of a sentence — after a character that is neither whitespace nor
 * sentence-ending punctuation. Mid-sentence, a capitalised form can only be the
 * formal address: "sie" (they/she) and "ihr" (her/their/you-plural) are lowercase
 * there. The one place capital and lowercase collide is the sentence start, which
 * is left to the count-capped check above rather than guessed at here.
 *
 * The German formal imperative always carries the pronoun ("versuchen Sie es"),
 * so this one pattern also covers imperatives; there is no separate verb list.
 */
const FORMAL_ADDRESS = /[^\s.!?…:]\s+(?:Sie|Ihnen|Ihr|Ihre|Ihren|Ihrem|Ihrer|Ihres)\b/

/**
 * The de values this branch added or edited, or null when there is nothing to
 * diff against (`I18N_BASE_REF` unset — a bare local run; CI always supplies it).
 *
 * Diff scope rather than a catalog-wide sweep, and the same reasoning as
 * `bnStyle`'s register gate: the inherited catalog is majority-Sie, so a
 * repo-wide assertion could only land as another baselined COUNT, and a count
 * cannot tell "one fixed" from "one fixed and one broken". Nothing is stored, so
 * two i18n branches have no ledger line to conflict on.
 */
function changedDeValues(): Record<string, string> | null {
  const baseRef = process.env.I18N_BASE_REF
  if (!baseRef) return null
  const git = (args: string[]) =>
    execFileSync('git', args, { cwd: REPO, encoding: 'utf-8', maxBuffer: 64 * 1024 * 1024 })
  // A ref that IS configured but cannot be resolved throws: a gate that cannot
  // run must fail, never pass quietly.
  git(['rev-parse', '--verify', `${baseRef}^{commit}`])
  let from: string
  try {
    from = git(['merge-base', baseRef, 'HEAD']).trim()
  } catch {
    // CI checks out at depth 1 and fetches the base at depth 1 too, so there is
    // no shared history to find a merge base in; the base tip needs only the two
    // trees.
    from = baseRef
  }
  let base: Record<string, string> = {}
  try {
    base = flatten(JSON.parse(git(['show', `${from}:${CATALOG}`])))
  } catch {
    // No catalog at the base ref: every value in it is this branch's.
  }
  return Object.fromEntries(Object.entries(de).filter(([key, value]) => base[key] !== value))
}

describe('de register (style/de.md §4)', () => {
  it('[changed-values] addresses the reader as du, never Sie', () => {
    const changed = changedDeValues()
    if (changed === null) {
      // eslint-disable-next-line no-console -- stdout IS this gate's report channel: a gate that returns silently is one nobody can tell ran, and this skip is reachable on a bare local run
      console.log('[changed-values] skipped — I18N_BASE_REF is unset, so there is no branch to diff.')
      return
    }
    const bad = Object.entries(changed)
      .filter(([, value]) => FORMAL_ADDRESS.test(value))
      .map(([key, value]) => `${key}: ${JSON.stringify(value.slice(0, 60))}`)
    expect(bad, `${report(bad)}\n\nThere is no ceiling to raise for these — the value is yours.`)
      .toEqual([])
  })

  /**
   * Blocks already moved to du whole, so they are held to it catalog-wide: the
   * top bar, the dashboard pages and their components, and the shared API, App SDK,
   * hook, settings and shared-Crew messages. A block joins once its last Sie value is gone.
   */
  const DU_BLOCKS = [
    'api.',
    'app.',
    'appSdk.',
    'apps.commandBar.',
    'components.',
    'hooks.',
    'pages.',
    'settings.',
    'sharedCrew.',
  ]
  // The Dev Fleet page belongs to a built-in app; its strings leave core with the app.
  const BUILT_IN_APP_PAGE = 'pages.devFleetPage.'
  // A possessive at a sentence start ("Ihre Rolle") or just inside a bracket or
  // quote ("(Ihr AWS)") is the formal "your" here.
  // A sentence-start "Sie" is left alone: it is just as often "it" or "they".
  const FORMAL_POSSESSIVE_AT_START = /(?:^|[.!?…:]\s+|[(„])(?:Ihnen|Ihr|Ihre|Ihren|Ihrem|Ihrer|Ihres)\b/

  it('addresses the reader as du throughout the converted blocks', () => {
    const bad = Object.entries(de)
      .filter(([key]) => DU_BLOCKS.some(block => key.startsWith(block)) && !key.startsWith(BUILT_IN_APP_PAGE))
      .filter(([, value]) => FORMAL_ADDRESS.test(value) || FORMAL_POSSESSIVE_AT_START.test(value))
      .map(([key, value]) => `${key}: ${JSON.stringify(value.slice(0, 60))}`)
    expect(bad, report(bad)).toEqual([])
  })
})

describe('de spelling (style/de.md §7)', () => {
  it('writes umlauts, never ae / oe / ue', () => {
    // A word whose ae/oe/ue spelling has an umlaut twin elsewhere in the catalog
    // is a transliteration ("ausfuehren" beside "ausführen"). "neue", "Quelle"
    // and "Issue" have no such twin, so they are never caught.
    const UMLAUT: Record<string, string> = { ae: 'ä', oe: 'ö', ue: 'ü', Ae: 'Ä', Oe: 'Ö', Ue: 'Ü' }
    const words = (value: string) => value.match(/\p{L}+/gu) ?? []
    const vocabulary = new Set(Object.values(de).flatMap(words))
    const bad = Object.entries(de)
      .filter(([, value]) => words(value).some(word =>
        /[aouAOU]e/.test(word) && vocabulary.has(word.replace(/[aouAOU]e/g, pair => UMLAUT[pair]))))
      .map(([key, value]) => `${key}: ${JSON.stringify(value.slice(0, 60))}`)
    expect(bad, report(bad)).toEqual([])
  })
})

describe('de terminology (style/de.md §7)', () => {
  it("renders 'turn' as Durchlauf, never Zug", () => {
    // Judged only where the English says "turn", so the browser loop's "moves"
    // keep their Zug.
    const bad = Object.keys(de)
      .filter(key => /\bturns?\b/i.test(en[key] ?? '')
        && /(?<!\p{L})(?:Zug|Zugs|Zuges|Züge|Zügen)(?!\p{L})/u.test(de[key]))
    expect(bad, report(bad)).toEqual([])
  })

  it("renders 'turn' as Durchlauf, never Runde, outside the apps' own strings", () => {
    // Judged only where the English says "turn", so a conductor's discussion
    // "round" keeps its Runde. Keys under `apps.` are left out: nearly all are a
    // built-in app's own strings, which leave core with the app.
    const bad = Object.keys(de)
      .filter(key => !key.startsWith('apps.') && /\bturns?\b/i.test(en[key] ?? '')
        && /(?<!\p{L})Runden?(?!\p{L})/u.test(de[key]))
    expect(bad, report(bad)).toEqual([])
  })

  it("renders 'colour theme' as Farb-Theme, never Farbthema", () => {
    // The onboarding appearance step shows its description beside its
    // "Farb-Theme" label, so a second spelling reads as a second setting.
    const bad = Object.keys(de).filter(key => /Farbthem/i.test(de[key]))
    expect(bad, report(bad)).toEqual([])
  })
})

describe('de compounds (style/de.md §6)', () => {
  // Shared by the ceiling below and its companion, so the two can never come to
  // disagree about what a violation is.
  const COMPOUND_CHECKS: Array<[RegExp, string]> = [
    [/\bSlack Integr/i, 'Slack-Integration'],
    [/\bGitHub Konto\b/, 'GitHub-Konto'],
    [/\bAPI Schlüssel\b/, 'API-Schlüssel'],
    [/\bMCP Server\b/, 'MCP-Server'],
  ]
  const violations = (values: Record<string, string>): string[] => {
    const bad: string[] = []
    for (const [key, value] of Object.entries(values)) {
      for (const [pattern, correct] of COMPOUND_CHECKS) {
        if (pattern.test(value)) {
          bad.push(`${key}: should be '${correct}'`)
        }
      }
    }
    return bad
  }

  it('English-origin compounds use a hyphen, not a space', () => {
    // Common violations: "Slack Integration" should be "Slack-Integration"
    const bad = violations(de)
    expect(bad.length, report(bad)).toBeLessThanOrEqual(12)
  })

  // The ceiling's companion: it tolerates the inherited catalog, but it cannot say
  // whose violation it is, so a branch that adds one rides under it until the count
  // crosses and the round that reds belongs to someone else. See
  // docs/ci/i18n-gates.md.
  it('[changed-values] hyphenates English-origin compounds at zero tolerance', () => {
    const changed = changedDeValues()
    if (changed === null) {
      // eslint-disable-next-line no-console -- stdout IS this gate's report channel, and this skip is reachable on a bare local run
      console.log('[changed-values] skipped — I18N_BASE_REF is unset, so there is no branch to diff.')
      return
    }
    const bad = violations(changed)
    expect(bad, `${report(bad)}\n\nThere is no ceiling to raise for these — the value is yours.`)
      .toEqual([])
  })
})
