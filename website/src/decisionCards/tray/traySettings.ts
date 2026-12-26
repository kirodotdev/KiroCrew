/**
 * The decision tray's settings: where it goes when minimized, whether a new card opens it again on
 * a phone, and which end of the row a new card takes. Kept per browser, under one versioned key; a
 * value that cannot be read, or is not one of the choices, is the default.
 */
import { useSyncExternalStore } from 'react'

/** On a computer: the window's bottom right corner, or beside the Focus mode button. Where the tray stands it would cover the page's input box. */
export const WIDE_TARGETS = ['corner', 'focus'] as const
export type WideTarget = (typeof WIDE_TARGETS)[number]
/** On a phone: an icon in the top bar, or where it stands. */
export const PHONE_TARGETS = ['bar', 'place'] as const
export type PhoneTarget = (typeof PHONE_TARGETS)[number]
export const NEW_CARD_ENDS = ['first', 'last'] as const
export type NewCardEnd = (typeof NEW_CARD_ENDS)[number]

export interface TraySettings {
  minimizeTo: WideTarget
  minimizeToPhone: PhoneTarget
  /** On a phone, a card that arrives while the tray is minimized opens it. A computer's tray has its own rule (`DecisionTray`). */
  expandOnNew: boolean
  newCards: NewCardEnd
}

export const TRAY_SETTINGS_KEY = 'kirocrew.decisionTray.settings.v1'
export const TRAY_DEFAULTS: Readonly<TraySettings> = {
  minimizeTo: 'focus', minimizeToPhone: 'bar', expandOnNew: false, newCards: 'first',
}

/** The settings a stored value says, each one that cannot be read at its default. */
export function parseTraySettings(raw: string | null): TraySettings {
  let v: Record<string, unknown> = {}
  try {
    const parsed: unknown = JSON.parse(raw ?? '{}')
    if (parsed && typeof parsed === 'object') v = parsed as Record<string, unknown>
  } catch { /* not JSON: every setting is its default */ }
  const pick = <T extends string>(of: readonly T[], x: unknown, d: T): T => of.find(o => o === x) ?? d
  return {
    minimizeTo: pick(WIDE_TARGETS, v.minimizeTo, TRAY_DEFAULTS.minimizeTo),
    minimizeToPhone: pick(PHONE_TARGETS, v.minimizeToPhone, TRAY_DEFAULTS.minimizeToPhone),
    expandOnNew: typeof v.expandOnNew === 'boolean' ? v.expandOnNew : TRAY_DEFAULTS.expandOnNew,
    newCards: pick(NEW_CARD_ENDS, v.newCards, TRAY_DEFAULTS.newCards),
  }
}

const listeners = new Set<() => void>()
let raw: string | null | undefined
let now: TraySettings = TRAY_DEFAULTS

/** The settings now: the same object until one changes. */
export function readTraySettings(): TraySettings {
  let next: string | null = null
  // A browser that keeps nothing (private mode) holds the last choice for as long as the page lives.
  try { next = localStorage.getItem(TRAY_SETTINGS_KEY) } catch { return now }
  if (next !== raw) { raw = next; now = parseTraySettings(next) }
  return now
}

export function setTraySettings(change: Partial<TraySettings>): void {
  const next = { ...readTraySettings(), ...change }
  const text = JSON.stringify(next)
  try { localStorage.setItem(TRAY_SETTINGS_KEY, text); raw = text } catch { /* the choice lasts this page */ }
  now = next
  for (const l of [...listeners]) l()
}

function subscribe(l: () => void): () => void {
  const other = (e: StorageEvent) => { if (e.key === TRAY_SETTINGS_KEY || e.key === null) l() }
  listeners.add(l)
  window.addEventListener('storage', other)
  return () => { listeners.delete(l); window.removeEventListener('storage', other) }
}

export function useTraySettings(): TraySettings {
  return useSyncExternalStore(subscribe, readTraySettings, () => TRAY_DEFAULTS)
}
