import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import Modal from '../../../components/Modal'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { useComposerDraftSelector, type ComposerDraftStore } from '../../../chat-core/composer/draftStore'
import { CONFIRM_DEAD_TIME_MS } from '../../../components/useOverLimitSendConfirm'
import { clearExternalPrefill, runConfirmedExternalPrefill, addExternalPrefillReviewer, useExternalPrefill } from '../../../utils/externalPrefill'

const isNonBlank = (text: string) => text.trim() !== ''

/**
 * Ends the mark on a session once its composer was emptied. Only a change from
 * text to empty counts: the mark lands in the same commit that seeds the text,
 * and the page still reads the composer as empty for that one render. The
 * blank fact is selected here, so the page re-renders only when it flips.
 */
export function useClearExternalPrefillWhenEmpty(activeSlot: string | null, composerDraft: ComposerDraftStore): void {
  const inputNonBlank = useComposerDraftSelector(composerDraft, isNonBlank)
  const prev = useRef<{ slot: string | null; nonBlank: boolean }>({ slot: activeSlot, nonBlank: inputNonBlank })
  useEffect(() => {
    const before = prev.current
    prev.current = { slot: activeSlot, nonBlank: inputNonBlank }
    if (activeSlot && before.slot === activeSlot && before.nonBlank && !inputNonBlank) clearExternalPrefill(activeSlot)
  }, [activeSlot, inputNonBlank])
}

/**
 * The review dialog for text an external link put in the composer. `send()` and
 * `steer()` hand a held send here (`passExternalPrefillReview`) instead of sending
 * it. `Submit` runs that send as confirmed and ends the mark once it is delivered;
 * `Close` keeps the text and the mark and sends nothing. Mount once per page.
 */
export function useExternalPrefillReviewDialog(activeSlot: string | null): ReactNode {
  const marked = useExternalPrefill(activeSlot)
  const [held, setHeld] = useState<{ slot: string; run: () => unknown; text: string } | null>(null)
  const open = marked && held !== null && held.slot === activeSlot
  const heldRef = useRef(held); heldRef.current = held
  const activeSlotRef = useRef(activeSlot); activeSlotRef.current = activeSlot
  // When the dialog last showed or the window last regained focus. Submit is ignored
  // for CONFIRM_DEAD_TIME_MS after it, so the click that opened the dialog cannot
  // be followed by a click on Submit before anyone read the prompt.
  const armedAt = useRef(0)

  useEffect(() => {
    return addExternalPrefillReviewer((slot, run, text) => {
      if (slot !== activeSlotRef.current) return false
      armedAt.current = Date.now()
      setHeld({ slot, run, text })
      return true
    })
  }, [])

  useEffect(() => {
    if (!open) return
    // The dialog is showing again, e.g. back from another session with the send still held.
    armedAt.current = Date.now()
    const rearm = () => { armedAt.current = Date.now() }
    window.addEventListener('focus', rearm)
    return () => window.removeEventListener('focus', rearm)
  }, [open])

  const close = useCallback(() => setHeld(null), [])
  const submit = useCallback(async () => {
    if (Date.now() - armedAt.current < CONFIRM_DEAD_TIME_MS) return
    const pending = heldRef.current
    setHeld(null)
    if (!pending) return
    const result = await runConfirmedExternalPrefill(pending.slot, pending.run)
    // A send that was refused (`false`) leaves the text in the box, still unreviewed.
    if (result !== false) clearExternalPrefill(pending.slot)
  }, [])

  return (
    <Modal
      open={open}
      onClose={close}
      title={i18nT('pages.chatPage.external_prefill_title')}
      maxWidth={440}
      guideTrustRoot
      footer={
        <>
          {/* Focus starts here so a held or repeated Enter lands on Close, never on Submit. */}
          <Btn autoFocus onClick={close}>{i18nT('pages.chatPage.external_prefill_close')}</Btn>
          <Btn primary onClick={() => { void submit() }}>{i18nT('pages.chatPage.external_prefill_submit')}</Btn>
        </>
      }
      deferInitialFocus
    >
      {/* Plain text only: a React text child is never parsed as HTML or markdown. */}
      <pre
        // A scrollable block must be focusable so the keyboard can scroll a long prompt.
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
        role="region"
        aria-label={i18nT('pages.chatPage.external_prefill_title')}
        data-testid="external-prefill-text"
        className="text-sm text-text whitespace-pre-wrap break-words m-0 mb-3 p-2 max-h-60 overflow-y-auto rounded border border-border font-mono"
      >{held?.text ?? ''}</pre>
      <p className="text-sm text-text break-words m-0">{i18nT('pages.chatPage.external_prefill_body')}</p>
    </Modal>
  )
}
