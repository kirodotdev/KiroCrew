import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import Modal from '../../../components/Modal'
import { Btn } from '../../../components/ui'
import { i18nT } from '../../../i18n/t'
import { clearExternalPrefill, runConfirmedExternalPrefill, addExternalPrefillReviewer, useExternalPrefill } from '../../../utils/externalPrefill'
import { useComposerDraftSelector, type ComposerDraftStore } from '../../../chat-core/composer/draftStore'

const isNonBlank = (text: string) => text.trim() !== ''

/**
 * Ends the mark on a session once its composer was emptied. Only a change from
 * text to empty counts: the mark lands in the same commit that seeds the text,
 * and the page still reads the composer as empty for that one render. The page
 * re-renders only when the draft flips between blank and not blank.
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

/** How long Submit ignores presses after the dialog opens, and after the window comes back to the front. */
export const EXTERNAL_PREFILL_ARM_MS = 500

/**
 * False for `EXTERNAL_PREFILL_ARM_MS` after `open` turns true, and again after the
 * window regains focus or becomes visible: the click that opened the dialog, and a
 * quick second click or key press after it, cannot land on Submit.
 */
function useSubmitArmed(open: boolean, held: unknown): boolean {
  const [armed, setArmed] = useState(false)
  useEffect(() => {
    setArmed(false)
    if (!open) return
    let timer: ReturnType<typeof setTimeout> | undefined
    const disarm = () => { clearTimeout(timer); setArmed(false) }
    const arm = () => { disarm(); timer = setTimeout(() => setArmed(true), EXTERNAL_PREFILL_ARM_MS) }
    const onVisibility = () => { if (document.visibilityState === 'visible') arm(); else disarm() }
    arm()
    window.addEventListener('focus', arm)
    window.addEventListener('blur', disarm)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      clearTimeout(timer)
      window.removeEventListener('focus', arm)
      window.removeEventListener('blur', disarm)
      document.removeEventListener('visibilitychange', onVisibility)
    }
    // `held` too: a send held again with changed text restarts the delay.
  }, [open, held])
  return armed
}

/**
 * The review dialog for text an external link put in the composer. `send()` and
 * `steer()` hand a held send here (`passExternalPrefillReview`) instead of sending
 * it. `Submit` runs that send as confirmed and ends the mark once it is delivered;
 * `Close` keeps the text and the mark and sends nothing. Submit is not ready while
 * `useSubmitArmed` says so. Mount once per page.
 */
export function useExternalPrefillReviewDialog(activeSlot: string | null): ReactNode {
  const marked = useExternalPrefill(activeSlot)
  const [held, setHeld] = useState<{ slot: string; run: () => unknown; text: string } | null>(null)
  const open = marked && held !== null && held.slot === activeSlot
  const armed = useSubmitArmed(open, held)
  const heldRef = useRef(held); heldRef.current = held
  const activeSlotRef = useRef(activeSlot); activeSlotRef.current = activeSlot

  useEffect(() => {
    return addExternalPrefillReviewer((slot, run, text) => {
      // A send for a slot this page is not showing belongs to another page's dialog.
      if (slot !== activeSlotRef.current) return false
      setHeld({ slot, run, text })
      return true
    })
  }, [])

  const close = useCallback(() => setHeld(null), [])
  const submit = useCallback(async () => {
    const pending = heldRef.current
    setHeld(null)
    if (!pending) return
    // When the composer no longer holds `pending.text`, the send is held again and the dialog shows the new text.
    const result = await runConfirmedExternalPrefill(pending.slot, pending.run, pending.text)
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
          {/* Not ready (muted, aria-disabled) for a short time after the dialog or the window comes up; a press then does nothing. */}
          <Btn
            primary
            aria-disabled={!armed || undefined}
            className="aria-disabled:bg-bg-hover aria-disabled:text-muted aria-disabled:border-transparent aria-disabled:shadow-none aria-disabled:opacity-60 aria-disabled:cursor-not-allowed"
            onClick={() => { if (armed) void submit() }}
          >{i18nT('pages.chatPage.external_prefill_submit')}</Btn>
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
