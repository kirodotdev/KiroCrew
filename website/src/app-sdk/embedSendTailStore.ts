import { DRAFT_MAX_ENTRIES, DRAFT_TTL_MS } from '../utils/draftConstants'
import { createSlotDraftStore } from '../utils/slotDraftStore'

import { hostTextDigest, type HostSendProof, type SendTail } from './embedSendTails'
import { registerModuleStateReset } from '../lib/moduleStateReset'

const STORE_KEY = 'mc-embed-send-tails'
// Far below the text stores' 2 MB: they share one ~5 MB origin quota, and a tail holds only notice text.
const MAX_STORE_BYTES = 256 * 1024
const MAX_PERSISTED_TAIL_BYTES = 8 * 1024
const keyOf = (app: string, slot: string): string => [app, slot].join('\u0000')

function tailForPersistence(tail: SendTail, slot: string): SendTail {
  const persisted = { ...tail, slot }
  if (JSON.stringify(persisted).length <= MAX_PERSISTED_TAIL_BYTES) return persisted
  const { restore: _restore, hostProof, ...metadata } = persisted
  const bounded = hostProof ? { hostProof: boundedHostProof(hostProof) } : {}
  return tail.restore ? { ...metadata, ...bounded, restoreDropped: true } : { ...metadata, ...bounded }
}

function boundedHostProof(proof: HostSendProof): HostSendProof {
  if (proof.text === undefined) return proof
  const text = proof.text.trim()
  return { anchor: proof.anchor, slot: proof.slot, textDigest: hostTextDigest(text), textLength: text.length }
}

function sanitizeHostProof(value: unknown): HostSendProof | undefined | null {
  if (value === undefined) return undefined
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const proof = value as Record<string, unknown>
  if (
    (proof.anchor !== null && typeof proof.anchor !== 'string') ||
    typeof proof.slot !== 'string'
  ) return null
  const position = { anchor: proof.anchor, slot: proof.slot }
  if (typeof proof.text === 'string' && proof.textDigest === undefined && proof.textLength === undefined) {
    return { ...position, text: proof.text }
  }
  if (
    proof.text === undefined &&
    typeof proof.textDigest === 'string' &&
    typeof proof.textLength === 'number' &&
    Number.isInteger(proof.textLength) &&
    proof.textLength >= 0
  ) return { ...position, textDigest: proof.textDigest, textLength: proof.textLength }
  return null
}

function sanitizeTail(value: unknown): SendTail | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const tail = value as Record<string, unknown>
  if (
    (tail.role !== 'error' && tail.role !== 'notice') ||
    typeof tail.content !== 'string' ||
    typeof tail.sendId !== 'string' ||
    (tail.settled !== undefined && typeof tail.settled !== 'boolean') ||
    (tail.hidden !== undefined && typeof tail.hidden !== 'boolean') ||
    (tail.restoreDropped !== undefined && typeof tail.restoreDropped !== 'boolean') ||
    (tail.slot !== undefined && typeof tail.slot !== 'string')
  ) return null

  let restore: SendTail['restore']
  if (tail.restore !== undefined) {
    if (!tail.restore || typeof tail.restore !== 'object' || Array.isArray(tail.restore)) return null
    const candidate = tail.restore as Record<string, unknown>
    if (
      typeof candidate.text !== 'string' ||
      typeof candidate.before !== 'string' ||
      typeof candidate.after !== 'string'
    ) return null
    restore = { text: candidate.text, before: candidate.before, after: candidate.after }
  }

  let restoreFiles: string[] | undefined
  if (tail.restoreFiles !== undefined) {
    if (!Array.isArray(tail.restoreFiles) || !tail.restoreFiles.every(path => typeof path === 'string')) return null
    restoreFiles = [...tail.restoreFiles]
  }

  const hostProof = sanitizeHostProof(tail.hostProof)
  if (hostProof === null) return null
  return {
    role: tail.role,
    content: tail.content,
    sendId: tail.sendId,
    ...(restore ? { restore } : {}),
    ...(restoreFiles ? { restoreFiles } : {}),
    ...(hostProof ? { hostProof } : {}),
    ...(tail.settled === undefined ? {} : { settled: tail.settled }),
    ...(tail.hidden === undefined ? {} : { hidden: tail.hidden }),
    ...(tail.restoreDropped === undefined ? {} : { restoreDropped: tail.restoreDropped }),
    ...(tail.slot === undefined ? {} : { slot: tail.slot }),
  }
}

function sanitizeTails(value: unknown): SendTail[] | null {
  if (!Array.isArray(value)) return null
  const tails = value.map(sanitizeTail).filter((tail): tail is SendTail => tail !== null)
  return tails.length ? tails : null
}

const store = createSlotDraftStore<SendTail[]>({
  key: STORE_KEY,
  storage: 'local',
  ttlMs: DRAFT_TTL_MS,
  maxEntries: DRAFT_MAX_ENTRIES,
  maxStoreBytes: MAX_STORE_BYTES,
  sanitize: sanitizeTails,
})

export function readEmbedSendTails(app: string, slot: string): SendTail[] {
  return (store.load()[keyOf(app, slot)] ?? []).map(tail => ({ ...tail, slot }))
}

export function writeEmbedSendTails(app: string, slot: string, tails: SendTail[]): void {
  const entries = store.load()
  store.set(entries, keyOf(app, slot), tails.map(tail => tailForPersistence(tail, slot)))
  store.save(entries)
}

export function __resetForTests(): void {
  store.__resetForTests?.()
}
registerModuleStateReset(__resetForTests)
