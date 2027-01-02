/** The class of an owner action, which says who may answer it for the owner. */
export type OwnerActionRisk = 'low' | 'high' | 'owner_types' | 'no_question'

/** One owner action a registry row's `ownerActions` disclosure lists, as the install card shows it. */
export interface DeclaredOwnerAction {
  kind: string
  /** `core` performs it itself; `app` is the app's own kind, which core asks about for it. */
  performer: 'core' | 'app'
  /** For an app kind, core's words for it (the verb's words and the declared object). */
  words: string
  risk: OwnerActionRisk
  /** `<kind>@<digest>`: what the approval sends back, never shown. */
  entry: string
}

const RISKS: readonly string[] = ['low', 'high', 'owner_types', 'no_question']

/** The rows a disclosed `ownerActions` list carries, each with a kind and its grant entry. */
export function declaredOwnerActions(rows: unknown): DeclaredOwnerAction[] {
  if (!Array.isArray(rows)) return []
  return rows.flatMap(row => {
    const { kind, performer, words, risk, entry } = (row ?? {}) as Record<string, unknown>
    if (typeof kind !== 'string' || !kind || typeof entry !== 'string' || !entry) return []
    return [{
      kind,
      performer: performer === 'app' ? 'app' : 'core',
      words: typeof words === 'string' ? words : '',
      risk: (typeof risk === 'string' && RISKS.includes(risk) ? risk : 'high') as OwnerActionRisk,
      entry,
    }]
  })
}
