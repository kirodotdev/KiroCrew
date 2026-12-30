/** `permissions.kasSession` as its string lists, or `undefined` when it names nothing. */
export function knownKasSession(value: unknown): { modes: string[]; settings: string[] } | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const strings = (v: unknown) => (Array.isArray(v) ? v.filter((e): e is string => typeof e === 'string') : [])
  const { modes, settings } = value as { modes?: unknown; settings?: unknown }
  const known = { modes: strings(modes), settings: strings(settings) }
  return known.modes.length || known.settings.length ? known : undefined
}
