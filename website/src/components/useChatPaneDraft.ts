import { useState, useRef, useCallback, useEffect, useLayoutEffect, useMemo } from 'react'
import { type PaneDraft, type PaneDraftHost, textPrint, hasPaneListener, readPaneDraft, takePaneDraft, takePaneDraftSwap, takePaneDraftReply, writePaneDraft, mergePaneDraft, subscribePaneDraft } from '../utils/chatPaneDrafts'
import { forgetSendRecovery } from '../utils/sendRecoveryStore'
import type { RecoveredSends } from './useDeliveryWarningStrip'
import { DRAFT_SAVE_DEBOUNCE_MS, mergeReplyIntoDraft } from '../utils/chatDrafts'
import { type PasteBlock, mergeCarriedDraft } from '../utils/pasteTokens'
import { useComposerPastes } from '../chat-core/composer/composerPastes'
import type { MessageQuote } from '../chat-core/composer/messageQuote'
import { parseDirTokens } from '../utils/fileTokens'
import { useComposerArrivals } from '../utils/composerSendHolds'

/**
 * `ChatPane`'s composer draft: the typed text, the staged files and folder
 * tokens, and the collapsed paste blocks, all pane-LOCAL. It parks the draft
 * per slot when the pane is rebound or unmounted and restores it on return,
 * takes late arrivals (recoveries, upload results) for the slot on screen, and
 * hands a refused payload back (`restoreIntoComposer`) into the live composer,
 * the sending slot's parked draft, or the host page's copy of a slot whose
 * Split View loan it handed back. The refs it returns are what the
 * pane's send, upload and queue paths read after an await.
 */

export function useChatPaneDraft(slotKey: string, host?: PaneDraftHost) {
  const [input, setInput] = useState('')
  const [pendingFiles, setPendingFiles] = useState<string[]>([])
  const pendingDirs = useMemo(() => parseDirTokens(input).map(t => t.rel), [input])
  // Collapsed paste blocks behind the `[ Paste #N · M lines ]` tokens in
  // `input`: the Paste atom, carried to ChatInput by the Composer root in ChatPane.tsx
  // (without it a large paste stays raw text). Pane-local like `input`, parked
  // and restored WITH it (chatPaneDrafts), expanded at send, cleared with it.
  // `read()` is the latest list ahead of a render, `install` swaps it on a
  // rebind, and `carry` brings a refused payload's blocks back renumbered past
  // the held ones -- synchronously, so two recoveries in one React batch
  // compose instead of the second dropping the first's blocks.
  const composerPastes = useComposerPastes()
  const { blocks: pasteBlocks, set: setPasteBlocks, read: readPastes, install: installPastes, carry: carryIntoComposer } = composerPastes
  // The composer is pane-LOCAL state, and a host may rebind one pane instance
  // to another slot without remounting it (the Members page mounts
  // `<ChatPane slotKey={activeSlot}>` with no key). Two things must then hold:
  // the text typed for member A must not ride along into B's composer, and a
  // recovery that lands AFTER the switch (a refused or unconfirmed send is in
  // flight for seconds) must go to A, not to whatever is on screen now. Both
  // are served by the pane's per-slot draft store (utils/chatPaneDrafts — the
  // repo's slot-draft-store mechanism, on the pane's own keys): on a slot
  // change the outgoing slot's composer is parked and the incoming slot's is
  // restored; a late recovery for a slot that is no longer shown merges into
  // that slot's parked draft. The store outlives the pane, so leaving the page
  // mid-flight loses nothing either.
  const slotKeyRef = useRef(slotKey)
  const inputRef = useRef(input)
  const pendingFilesRef = useRef(pendingFiles)
  // False once the pane is gone: a recovery or upload result that lands after
  // unmount has no composer to write to (a setState on an unmounted component
  // is a silent no-op), so it goes to the store instead.
  const mountedRef = useRef(false)
  // Read at mount, keep and park time only, so a new host object each render re-runs nothing.
  const hostRef = useRef(host)
  hostRef.current = host
  // The slot whose draft the host lent this pane, and whether the composer's
  // state holds the loan yet: until a render after the loan's merge was
  // queued, the composer has nothing newer to hand back (StrictMode's re-run
  // of the layout effect below comes first). Set in render, as `inputRef` is:
  // React may run a state updater as soon as it is queued.
  const hostedRef = useRef<string | null>(null)
  // The slots whose loan this pane handed back: the page owns their draft again until the pane binds one.
  const handedBackRef = useRef(new Set<string>())
  const loanQueuedRef = useRef(false)
  const shownRef = useRef(false)
  // Recovered sends in the live composer, parked with the text so a reload does not append it again.
  const appliedRef = useRef(new Set<string>())
  // The saved text a park taken without a loan supersedes (`PaneDraft.over`), kept on this pane's own park.
  const overRef = useRef<string | undefined>(undefined)
  // The quote staged beside the text: `useMessageQuote` writes it as it changes, and reads the parked one back.
  const quoteRef = useRef<MessageQuote | null>(null)
  // A parked or lent draft joins whatever the composer holds: its blocks
  // re-numbered past the held ones, its files added once.
  const mergeIn = useCallback((d: PaneDraft) => {
    if (d.text) {
      for (const id of d.applied ?? []) appliedRef.current.add(id)
      const carried = carryIntoComposer(d.text, d.pastes)
      setInput(cur => mergeCarriedDraft(cur, carried))
    }
    if (d.files.length) setPendingFiles(cur => [...cur, ...d.files.filter(f => !cur.includes(f))])
  }, [carryIntoComposer])
  // Hand the live composer back to the host as the lent slot's draft: whether
  // a saved copy holds it (true before there is anything to hand back), or
  // null when no loan is live.
  const keepLent = useCallback((done: boolean, park = done): boolean | null => {
    const slot = hostedRef.current
    const h = hostRef.current
    if (!slot || !h) return null
    if (!shownRef.current) return true
    const { shown: next, stored } = h.keep(slot, { text: inputRef.current, files: pendingFilesRef.current, pastes: readPastes(), applied: [...appliedRef.current] }, done, park)
    if (done) {
      handedBackRef.current.add(slot)
      hostedRef.current = null
    } else if (next && mountedRef.current) {
      inputRef.current = next.text
      pendingFilesRef.current = next.files
      setInput(next.text)
      setPendingFiles(next.files)
      installPastes(next.pastes)
    }
    return stored
  }, [readPastes, installPastes])
  // A stored park holds exactly these sends' text, or the user cleared it: their records retire.
  // A lent slot's draft goes back to the host, which retires them once its saved copy holds them,
  // or this store does as the host unmounts. What the host's stores refuse, here or at pagehide,
  // the host parks here itself.
  const parkLive = useCallback((slot: string, done = true) => {
    const kept = hostedRef.current === slot ? keepLent(done, true) : null
    const quote = quoteRef.current ?? undefined
    // The host has no place for a quote: it parks here beside the draft handed back, for the chat's next pane.
    if (kept !== null && quote) writePaneDraft(slot, { ...readPaneDraft(slot), quote })
    if (kept !== null && !shownRef.current) return
    if (kept === null) {
      const held = [...appliedRef.current]
      if (!writePaneDraft(slot, { text: inputRef.current, files: pendingFilesRef.current, pastes: readPastes(), quote, applied: inputRef.current ? held : [], over: overRef.current })) return
      for (const id of held) forgetSendRecovery(slot, id)
    }
    if (!inputRef.current) appliedRef.current.clear()
  }, [readPastes, keepLent])
  inputRef.current = input
  pendingFilesRef.current = pendingFiles
  if (loanQueuedRef.current) {
    loanQueuedRef.current = false
    shownRef.current = true
  }
  // A LAYOUT effect, not a passive one: `slotKeyRef` and the park/take below
  // must move in the same commit as the `slotKey` prop. With a passive effect
  // there is a gap between the commit and the effect in which the ref still
  // names the OLD slot, so a recovery resolving in that gap (a refusal for
  // the slot just left) reads `forSlot === slotKeyRef.current`, writes into
  // the live composer, and is then overwritten when this effect parks the
  // stale input and installs the incoming slot's draft — the refused text
  // would be lost. Rebinding during commit closes that window.
  useLayoutEffect(() => {
    mountedRef.current = true
    const prev = slotKeyRef.current
    if (prev !== slotKey) {
      parkLive(prev)
      slotKeyRef.current = slotKey
      overRef.current = undefined
    }
    // A Split View pane shows the host page's draft of the chat too, so the
    // chat opens in the pane with what was typed in the page. A loan whose
    // merge is still queued (StrictMode's re-run) is not taken twice.
    const host = hostRef.current && !(hostedRef.current === slotKey && !shownRef.current) ? hostRef.current : undefined
    const lent = host?.lend(slotKey) ?? null
    // Take, not read: once a slot is live in this composer, the composer is
    // the one copy — the store entry is cleared so a later park cannot
    // overwrite an arrival that came in between.
    let parked = takePaneDraft(slotKey)
    quoteRef.current = parked.quote ?? null
    let loan = lent
    // Only once the host lends (a refused loan leaves the pane its park): a park the host made of
    // a draft it still holds is an older copy, left for the loan, which brings its recovered sends'
    // ids. One that grew from that park, or that names the lent text (`over`: a reload, a new page)
    // or equals it, replaced it: the lend adds only its files. Otherwise both are kept, even when one
    // text holds the other.
    const owned = lent ? host?.ownsPark(slotKey, parked) : null
    if (lent && owned === 'older') {
      loan = { ...lent, applied: parked.applied }
      parked = { text: '', files: [], pastes: [] }
    } else if (lent && (owned === 'newer' || parked.over === textPrint(lent.text) || parked.text === lent.text)) loan = { ...lent, text: '' }
    if (lent) overRef.current = undefined
    else if (parked.over) overRef.current = parked.over
    if (prev !== slotKey) {
      appliedRef.current = new Set(parked.applied)
      setInput(parked.text)
      setPendingFiles(parked.files)
      // Installed, not merely set (see `composerPastes` above): a recovery for the
      // incoming slot that lands in this same commit carries on top of ITS
      // parked blocks, not the outgoing slot's.
      installPastes(parked.pastes)
    } else {
      // First mount: pick up whatever this slot parked before (a page the user
      // left mid-draft, a recovery that landed while the pane was gone).
      mergeIn(parked)
    }
    handedBackRef.current.delete(slotKey)
    if (host) {
      hostedRef.current = lent ? slotKey : null
      shownRef.current = false
      loanQueuedRef.current = !!lent
      if (loan) mergeIn(loan)
    }
    // While this slot is on screen, a late arrival for it (a recovery or upload
    // result from a PREVIOUS pane instance that showed the same slot, then
    // unmounted) is handed straight to the live composer. Without this it would
    // sit in the store until this pane's own park overwrote it.
    const unsubscribe = subscribePaneDraft(slotKey, () => {
      const arrived = takePaneDraft(slotKey)
      // A suggested prompt replacing the one it put here before, while the
      // composer still holds that one untouched (`swapPaneDraftText`).
      const swap = takePaneDraftSwap(slotKey)
      // A dashboard page's reply, not added again when already a paragraph here.
      const reply = takePaneDraftReply(slotKey)
      if (arrived.text) {
        for (const id of arrived.applied ?? []) appliedRef.current.add(id)
        const carried = carryIntoComposer(arrived.text, arrived.pastes)
        setInput(cur => (swap !== undefined && cur.trim() === swap ? carried.text
          : reply !== undefined ? mergeReplyIntoDraft(cur, carried.text)
            : mergeCarriedDraft(cur, carried)))
      }
      if (arrived.files.length) setPendingFiles(cur => [...cur, ...arrived.files.filter(f => !cur.includes(f))])
    })
    // Unmount (or the next rebind, which runs this cleanup first): park the
    // live composer so nothing typed or recovered is lost with the instance.
    return () => {
      unsubscribe()
      mountedRef.current = false
      parkLive(slotKeyRef.current)
    }
  }, [slotKey, carryIntoComposer, installPastes, parkLive, mergeIn])
  // While the host lends this slot's draft, its saved copy follows the
  // composer: a crash or a closed tab keeps what was typed here.
  useEffect(() => {
    if (!hostedRef.current || !shownRef.current) return
    const timer = setTimeout(() => keepLent(false), DRAFT_SAVE_DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [input, pendingFiles, pasteBlocks, keepLent])
  // A page reload never unmounts the pane, so the park in the cleanup above
  // never runs and the unsent text would be gone (an update's gateway restart
  // reloads every open tab). Park it on `pagehide` too: sessionStorage outlives
  // a reload of the same tab, and the first-mount take above hands it back. A
  // page restored from the back/forward cache still shows that text, so the
  // parked copy is taken back to keep the live composer the single copy.
  useEffect(() => {
    const park = () => parkLive(slotKeyRef.current, false)
    const unpark = (e: PageTransitionEvent) => { if (e.persisted) takePaneDraft(slotKeyRef.current) }
    window.addEventListener('pagehide', park)
    window.addEventListener('pageshow', unpark)
    return () => {
      window.removeEventListener('pagehide', park)
      window.removeEventListener('pageshow', unpark)
    }
  }, [parkLive])
  useComposerArrivals(slotKey, (paths, arrivalSlot) => {
    if (arrivalSlot !== slotKeyRef.current) return false
    setPendingFiles(previous => [
      ...previous,
      ...paths.filter(path => !previous.includes(path)),
    ])
    return true
  })
  /** Put a payload the server never accepted back into the composer.
   *
   *  APPEND, never replace and never DROP: a send is in flight for seconds and
   *  the user can type a fresh message in that window, so neither payload may
   *  overwrite the other — preferring the newer one silently discards the message
   *  the error row is telling them to retry, preferring the older one loses work
   *  they just did. `mergeRecoveredDraft` owns that rule for every recovery site
   *  in the app, this pane's two included (a failed `doSend` and a failed
   *  question-card fallback); attachments merge here as a set union so a file
   *  re-picked mid-flight is not double-attached.
   *
   *  `forSlot` is the slot the payload was typed into. When the pane has since
   *  been rebound to another slot — or unmounted altogether — the text goes
   *  into THAT slot's parked draft (shown again when the user returns to it)
   *  instead of into the composer the user is now looking at, which belongs to
   *  someone else's conversation, or into a component that no longer exists. A slot whose Split View
   *  loan the pane handed back is the host page's draft again, so the host's copy takes it first
   *  (`PaneDraftHost.restore`). `true` once in storage where no pane composer shows it (the host's
   *  saved copy included); in a live composer, `false` until its park stores it. */
  const restoreIntoComposer = useCallback((text: string, files: string[] = [], pastes: PasteBlock[] = [], forSlot: string = slotKeyRef.current, recovered?: RecoveredSends): boolean => {
    const live = mountedRef.current && forSlot === slotKeyRef.current
    // The text is already here or parked, with its blocks and files in the same entry: nothing to put back.
    if (recovered?.applied) return !live
    if (!live) {
      const shown = hasPaneListener(forSlot)
      // A draft this pane handed back is the page's again: the page's copy takes it, or else this store.
      if (!shown && handedBackRef.current.has(forSlot) && hostRef.current?.restore(forSlot, { text, files, pastes, applied: recovered?.ids.slice() })) return true
      return mergePaneDraft(forSlot, text, files, pastes, recovered?.ids) && !shown
    }
    for (const id of recovered?.ids ?? []) appliedRef.current.add(id)
    // The paste blocks behind the payload's tokens come back with it, numbered
    // past whatever the composer holds now, or the restored token would be a
    // chip with nothing behind it.
    const carried = carryIntoComposer(text, pastes)
    setInput(prev => mergeCarriedDraft(prev, carried))
    if (files.length) setPendingFiles(prev => [...prev, ...files.filter(f => !prev.includes(f))])
    return false
  }, [carryIntoComposer])

  /** Empty `slot`'s parked `text`, a command that ran once the pane had left the slot: in this
   *  store, or in the host's copy a loan handed it to. Parked files are not the command and stay.
   *  The host's copy is edited only for a slot whose loan this pane handed back. */
  const dropParked = useCallback((slot: string, text: string): boolean => {
    const handed = handedBackRef.current.has(slot)
    const parked = readPaneDraft(slot)
    if (parked.text.trim() !== text) return handed && !!hostRef.current?.drop(slot, text)
    writePaneDraft(slot, { text: '', files: parked.files, pastes: [], quote: parked.quote, over: parked.over })
    // A park of a draft the host still holds (`ownsPark`): the host's copy leaves the command too.
    if (handed && hostRef.current?.ownsPark(slot, parked) === 'older') hostRef.current.drop(slot, text)
    return true
  }, [])

  const isApplied = useCallback((slot: string, sendId: string): boolean => (slot === slotKeyRef.current && mountedRef.current
    ? !!inputRef.current && appliedRef.current.has(sendId) : !!readPaneDraft(slot).applied?.includes(sendId)), [])
  /** For a send taking the composer: the recovered sends leaving with it, handed back again if the send comes back. */
  const takeRecovered = useCallback((): RecoveredSends => { const ids = [...appliedRef.current]; appliedRef.current.clear(); return { ids, applied: false } }, [])
  // A memory switch's hand-over (runPaneMemorySwitch: `carryHostDraft`, then
  // `readDraft`). A lent draft moves in the page's copy, brought up to date
  // just before the page carries it, and the replacement pane borrows that
  // copy; the pane's own then hands over only what reached it after the carry
  // (an upload landing while the switch runs), or the draft would land twice.
  const carriedRef = useRef<PaneDraft | null>(null)
  const handOver = useCallback((carry: (from: string, next: string) => void) => (from: string, next: string) => {
    carriedRef.current = keepLent(false) !== null ? { text: inputRef.current, files: pendingFilesRef.current, pastes: readPastes() } : null
    carry(from, next)
  }, [keepLent, readPastes])
  const readDraft = useCallback((): PaneDraft => {
    const cur = { text: inputRef.current, files: pendingFilesRef.current, pastes: readPastes() }
    const carried = carriedRef.current
    carriedRef.current = null
    if (!carried) return cur
    const appended = cur.text.startsWith(carried.text)
    const held = new Set(carried.pastes.map(b => b.id))
    return {
      text: appended ? cur.text.slice(carried.text.length).replace(/^\n+/, '') : cur.text,
      files: cur.files.filter(f => !carried.files.includes(f)),
      pastes: appended ? cur.pastes.filter(b => !held.has(b.id)) : cur.pastes,
    }
  }, [readPastes])

  return {
    isApplied, takeRecovered, input, setInput, pendingFiles, setPendingFiles, pendingDirs, composerPastes, pasteBlocks, setPasteBlocks,
    readPastes, carryIntoComposer, slotKeyRef, inputRef, pendingFilesRef, quoteRef, mountedRef, restoreIntoComposer, dropParked, handOver, readDraft,
  }
}
