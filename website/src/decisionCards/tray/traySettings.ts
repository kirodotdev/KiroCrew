/**
 * The decision tray's settings: which end of the row a new card takes, and whether one opens by
 * itself. Kept per browser, under one versioned key; a value that cannot be read, or is not one of
 * the choices, is the default.
 */
import { useSyncExternalStore } from 'react'

export const NEW_CARD_ENDS = ['first', 'last'] as const
export type NewCardEnd = (typeof NEW_CARD_ENDS)[number]

export interface TraySettings {
  newCards: NewCardEnd
  /** Absent until the owner sets it, so it is not stored with another choice: the default is the device's (`opensNewCards`). */
  autoOpen?: boolean
}

/** Whether a new card opens by itself: the owner's choice, else yes on a computer or a tablet and no on a phone. */
export const opensNewCards = (s: TraySettings, phone: boolean) => s.autoOpen ?? !phone

export const TRAY_SETTINGS_KEY = 'kirocrew.decisionTray.settings.v1'
export const TRAY_DEFAULTS: Readonly<TraySettings> = { newCards: 'first' }

/** The settings a stored value says, each one that cannot be read at its default. */
export function parseTraySettings(raw: string | null): TraySettings {
  let v: Record<string, unknown> = {}
  try {
    const parsed: unknown = JSON.parse(raw ?? '{}')
    if (parsed && typeof parsed === 'object') v = parsed as Record<string, unknown>
  } catch { /* not JSON: every setting is its default */ }
  return {
    newCards: NEW_CARD_ENDS.find(o => o === v.newCards) ?? TRAY_DEFAULTS.newCards,
    ...(typeof v.autoOpen === 'boolean' ? { autoOpen: v.autoOpen } : {}),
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
