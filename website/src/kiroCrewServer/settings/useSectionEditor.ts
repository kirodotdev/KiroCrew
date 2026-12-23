/**
 * One settings section's editor state: the saved view from the server, the
 * draft the form edits (a plain JSON document), and save / revert.
 *
 * Secrets follow the server's settings contract (kirocrew-server.md § 5): a
 * stored secret reads back as `"vault:<name>"` with a hint in `secrets`; a new
 * value goes out as `{"set": value}`, which the server seals; an `env:NAME` or
 * `file:/path` reference is kept as the string it is.
 */
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { portalApi } from '../api'
import { QK } from '../queries'
import type { SettingsDoc, SettingsView } from '../types'

export type Doc = SettingsDoc

export function clone<T>(value: T): T {
  return value === undefined ? value : (JSON.parse(JSON.stringify(value)) as T)
}

export interface SectionEditor {
  view: SettingsView | undefined
  doc: Doc
  /** Change the draft: `fn` edits a copy in place. */
  update: (fn: (draft: Doc) => void) => void
  reset: () => void
  /** Bumped by `reset`, so fields holding local state start over. */
  generation: number
  dirty: boolean
  isPending: boolean
  loadError: unknown
  refetch: () => void
  save: (outgoing?: Doc) => Promise<boolean>
  saving: boolean
  saveError: unknown
  revert: () => Promise<boolean>
  reverting: boolean
}

export function useSectionEditor(id: string): SectionEditor {
  const client = useQueryClient()
  const query = useQuery({ queryKey: QK.section(id), queryFn: () => portalApi.getSettings(id) })
  const [doc, setDoc] = useState<Doc>({})
  const [generation, setGeneration] = useState(0)
  const saved = query.data?.settings
  useEffect(() => { if (saved) setDoc(clone(saved)) }, [saved])
  const dirty = useMemo(() => !!saved && JSON.stringify(saved) !== JSON.stringify(doc), [saved, doc])
  const adopt = (view: SettingsView) => {
    client.setQueryData(QK.section(id), view)
    void client.invalidateQueries({ queryKey: QK.settings, exact: true })
    void client.invalidateQueries({ queryKey: QK.info })
  }
  const saveM = useMutation({ mutationFn: (outgoing: Doc) => portalApi.saveSettings(id, outgoing), onSuccess: adopt })
  const revertM = useMutation({ mutationFn: () => portalApi.revertSettings(id), onSuccess: adopt })
  return {
    view: query.data,
    doc,
    update: fn => setDoc(current => {
      const next = clone(current)
      fn(next)
      return next
    }),
    reset: () => { if (saved) setDoc(clone(saved)); setGeneration(g => g + 1) },
    generation,
    dirty,
    isPending: query.isPending,
    loadError: query.error,
    refetch: () => { void query.refetch() },
    save: async (outgoing = doc) => {
      try { await saveM.mutateAsync(outgoing); return true } catch { return false }
    },
    saving: saveM.isPending,
    saveError: saveM.error,
    revert: async () => {
      try { await revertM.mutateAsync(); return true } catch { return false }
    },
    reverting: revertM.isPending,
  }
}

/** Is `value` a stored secret (`vault:<name>`)? */
export function isStored(value: unknown): value is string {
  return typeof value === 'string' && value.startsWith('vault:')
}

/** An `env:NAME` or `file:/path` reference, kept as written. */
export function isReference(value: string): boolean {
  return /^(env:|file:\/)/.test(value)
}

/** What a typed secret becomes in the document. */
export function secretValue(typed: string): string | { set: string } | undefined {
  const value = typed.trim()
  if (!value) return undefined
  return isReference(value) ? value : { set: value }
}

/** Set `doc[key]`, or delete it when `value` is empty or undefined. */
export function setOrDelete(doc: Doc, key: string, value: unknown): void {
  const empty = value === undefined || value === '' || (Array.isArray(value) && value.length === 0)
  if (empty) delete doc[key]
  else doc[key] = value
}

export const str = (v: unknown): string => (typeof v === 'string' ? v : '')
export const list = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [])
export const obj = (v: unknown): Doc => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Doc) : {})
export const ID_PATTERN = /^[a-z0-9][a-z0-9_-]{0,62}$/

/** A provider URL template from the server with its `{id}` filled in. */
export function fillProviderId(template: string | undefined, id: string): string {
  return (template ?? '').replace(/\{id\}/g, id)
}
