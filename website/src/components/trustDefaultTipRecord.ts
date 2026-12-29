import { safeGetItem, safeSetItem } from '../utils/safeStorage'

/** This browser's record for the default-Trust tip: the dashboard chats the
 *  person switched to Trust by hand, and whether the tip was answered. */
export const TRUST_DEFAULT_TIP_LS_KEY = 'mc-trust-default-tip'

/** Distinct chats switched to Trust by hand before the tip shows. */
export const TRUST_DEFAULT_TIP_AFTER = 3

const CHANGED_EVENT = 'mc-trust-default-tip-changed'

interface TipRecord { slots: string[]; done: boolean }

function readRecord(): TipRecord {
  try {
    const parsed: unknown = JSON.parse(safeGetItem(TRUST_DEFAULT_TIP_LS_KEY) || '{}')
    const rec = (parsed && typeof parsed === 'object' ? parsed : {}) as Partial<TipRecord>
    const slots = Array.isArray(rec.slots) ? rec.slots.filter((s): s is string => typeof s === 'string') : []
    return { slots, done: rec.done === true }
  } catch {
    return { slots: [], done: false }
  }
}

function writeRecord(rec: TipRecord): void {
  safeSetItem(TRUST_DEFAULT_TIP_LS_KEY, JSON.stringify(rec))
  window.dispatchEvent(new Event(CHANGED_EVENT))
}

/** The key the gateway mints for an unnamed New chat (`slot_registry.py`,
 *  `mint_key("chat", …)`): the only kind the new-chat default reaches. */
const PLAIN_CHAT_KEY = /^chat-\d+-\d+$/

/** Count one hand switch to Trust. Only a plain dashboard chat counts: the
 *  new-chat default reaches no other kind, so a tip about it would not help. */
export function recordManualTrustPick(slotKey: string): void {
  if (!PLAIN_CHAT_KEY.test(slotKey)) return
  const rec = readRecord()
  if (rec.done || rec.slots.includes(slotKey) || rec.slots.length >= TRUST_DEFAULT_TIP_AFTER) return
  writeRecord({ ...rec, slots: [...rec.slots, slotKey] })
}

/** Whether enough chats were switched by hand and the tip was not answered. */
export function trustDefaultTipDue(): boolean {
  const rec = readRecord()
  return !rec.done && rec.slots.length >= TRUST_DEFAULT_TIP_AFTER
}

/** The tip was answered (its setting link or "Don't show again"): never again. */
export function retireTrustDefaultTip(): void {
  writeRecord({ ...readRecord(), done: true })
}

export function subscribeTrustDefaultTip(onChange: () => void): () => void {
  window.addEventListener(CHANGED_EVENT, onChange)
  window.addEventListener('storage', onChange)
  return () => {
    window.removeEventListener(CHANGED_EVENT, onChange)
    window.removeEventListener('storage', onChange)
  }
}
