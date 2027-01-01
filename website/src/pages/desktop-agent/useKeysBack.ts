/**
 * Gives the keyboard back to the window the person was in, once a run has no use for
 * it here: what the person sent went on its way, a card was answered by a click, or the
 * person left the panel. The run then works in an app whose window has the keys, and what
 * the person types goes where they look.
 *
 * Never while something here can be typed in: the panel is held (`useAttention`), its
 * field has words, or a card is up. Nor as the keys come: who brings them with the menu
 * bar's Ask or a click wants them here. A card answered by a key or a screen reader gives
 * nothing back, since who has no pointer answers the next one the same way.
 *
 * The app decides which window that is, and does nothing when the panel has no keys
 * (`front-return.js`). An app that predates it keeps them here.
 *
 * Keys given back this way are elsewhere only once the person presses a key or a mouse
 * button elsewhere. Until then a click on the panel is what it was with the keys here: it
 * answers the next card at once, and is not spent on bringing them back. So the presses on
 * this computer are counted as the keys go, and again as such a click goes down: it is the
 * only one since, or the keys were elsewhere. With no count, they were.
 *
 * A press that brought the keys and has no use for them, a drag of the icon's grip, has them
 * on loan (`lend`): they go back as it ends, whatever is up here, with the count of its own press.
 */
import { useCallback, useEffect, useRef } from 'react'
import { api } from '../../api/client'
import type { Attention } from './useAttention'

/** How long the count of the presses is waited for, as the keys go back and as a click brings
 *  them. A busy computer answers late, and the app makes that click no later (`pressAgain`). */
export const COUNT_WAIT_MS = 800

const presses = () => Promise.race([
  api.desktopAgentPresses().catch(() => null),
  new Promise<null>(resolve => { setTimeout(() => resolve(null), COUNT_WAIT_MS) }),
])

const isField = (el: EventTarget | null) => el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement

/** The keys whose end macOS tells also while Command is held. */
const MODIFIERS = ['Shift', 'Control', 'Alt', 'Meta']

export interface KeysBackInputs {
  /** A run is live, or a request waits for its turn, and the panel is on a screen the person
   *  can see. Not while a request is still going out: its words can come back. */
  works: boolean
  cardUp: boolean
  /** The field has words. */
  words: boolean
  /** Counts what the person sent from the field (`DesktopAgentPanel.sent`). */
  sent: number
  attention: Pick<Attention, 'attended' | 'held' | 'letGo'>
  giveKeys: (() => void) | undefined
}

/** Whether the click that brings the keys now does what any click does. Null when the panel
 *  did not give them back since they were here. */
export type KeysStillHere = () => Promise<boolean> | null
/** Called as the press that brought the keys goes down. What it answers gives them back; *more*: how
 *  often the person pressed here since. */
export type LendKeys = () => (more: number) => void

export function useKeysBack({ works, cardUp, words, sent, attention: { attended, held, letGo }, giveKeys }: KeysBackInputs): { keysStillHere: KeysStillHere; lendKeys: LendKeys } {
  const free = works && !cardUp && !held && !words
  const now = useRef(free)
  now.current = free
  const working = useRef(works)
  working.current = works
  /** The keys that are down, by their code: their repeats, an Enter's too, would go to the
   *  other window. */
  const down = useRef(new Map<string, string>())
  const waits = useRef(false)
  /** What the person's last input here was. A click that no pointer made (a key's, a screen
   *  reader's) counts as a key. */
  const last = useRef<'click' | 'key' | null>(null)
  /** It was in a field, and not the Enter that sends, or a Tab that led there. */
  const inField = useRef(false)
  /** The presses until the keys were given back, or null. */
  const until = useRef<number | null>(null)
  const giving = useRef(false)
  const give = useCallback(async () => {
    waits.current = down.current.size > 0
    const may = () => !down.current.size && now.current && document.hasFocus()
    if (!giveKeys || giving.current || !may()) return
    giving.current = true
    const count = await presses()
    giving.current = false
    waits.current = down.current.size > 0
    // What the person did here meanwhile keeps the keys.
    if (!may()) return
    until.current = count
    giveKeys()
  }, [giveKeys])
  useEffect(() => {
    let tabbed = false
    const press = (e: KeyboardEvent) => {
      // macOS tells the end of Caps Lock only once it is off again.
      if (e.key !== 'CapsLock') down.current.set(e.code, e.key)
      last.current = 'key'
      inField.current = e.key !== 'Enter' && isField(e.target)
      tabbed = e.key === 'Tab'
    }
    // Any other focus can be the page's own.
    const focused = (e: FocusEvent) => { if (tabbed) inField.current = isField(e.target) }
    const up = (e: KeyboardEvent) => {
      down.current.delete(e.code)
      // macOS does not tell the end of any other key that Command was held with.
      if (e.key === 'Meta') for (const [code, key] of down.current) if (!MODIFIERS.includes(key)) down.current.delete(code)
      if (waits.current && !down.current.size) void give()
    }
    // The end of a key pressed here is not heard once the keys are elsewhere.
    const gone = () => { down.current.clear(); waits.current = false }
    const click = (e: MouseEvent) => {
      last.current = e.detail > 0 ? 'click' : 'key'
      inField.current = isField(e.target)
      tabbed = false
    }
    window.addEventListener('keydown', press, true)
    window.addEventListener('keyup', up, true)
    window.addEventListener('blur', gone)
    window.addEventListener('click', click, true)
    window.addEventListener('focusin', focused)
    return () => {
      window.removeEventListener('keydown', press, true)
      window.removeEventListener('keyup', up, true)
      window.removeEventListener('blur', gone)
      window.removeEventListener('click', click, true)
      window.removeEventListener('focusin', focused)
    }
  }, [give])
  const wasSent = useRef(sent)
  useEffect(() => {
    const went = wasSent.current !== sent
    wasSent.current = sent
    // A field in use again keeps them.
    if (!went || !works || words || inField.current) return
    last.current = null
    letGo()
  }, [sent, works, words, letGo])
  const wasUp = useRef(cardUp)
  useEffect(() => {
    const went = wasUp.current && !cardUp
    wasUp.current = cardUp
    if (went && last.current === 'click' && works && !words) letGo()
    if (free && !(went && last.current === 'key')) void give()
  }, [free, cardUp, works, words, letGo, give])
  useEffect(() => { if (!attended) void give() }, [attended, give])
  const keysStillHere = useCallback(() => {
    const before = until.current
    until.current = null
    return before === null ? null : presses().then(count => count === before + 1)
  }, [])
  const lendKeys = useCallback(() => {
    until.current = null
    let count: number | null = null
    if (working.current) void presses().then(now => { count = now })
    return (more: number) => {
      // One that is not here by now could hold a press elsewhere, too.
      until.current = count === null ? null : count + more
      giveKeys?.()
    }
  }, [giveKeys])
  return { keysStillHere, lendKeys }
}
