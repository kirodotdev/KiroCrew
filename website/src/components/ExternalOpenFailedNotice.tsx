import { useEffect, useRef, useState } from 'react'
import { i18nT } from '../i18n/t'
import { copyToClipboard } from '../utils/clipboard'
import ErrorNotice from './ErrorNotice'
import ShownLink from './ShownLink'

/** An editor link the desktop app asked the OS to open (`electron/external-scheme.js`). */
const EDITOR_LINK_RE = /^(vscode|vscode-insiders|kiro):\/\//

/** A modal dialog is open: Radix marks its content `role="dialog"` with `data-state="open"`. */
function modalOpen(): boolean {
  return document.querySelector('[role="dialog"][data-state="open"], [role="alertdialog"][data-state="open"]') !== null
}

/** Whether a modal dialog is open now, kept current as dialogs open and close. */
function useModalOpen(active: boolean): boolean {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    if (!active) return
    const read = () => setOpen(modalOpen())
    read()
    const observer = new MutationObserver(read)
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-state', 'role'] })
    return () => observer.disconnect()
  }, [active])
  return open
}

/**
 * The desktop app's word that the OS refused to open a link this window asked
 * for (`electron/external-scheme.js`, `openExternalSafely`). Without it a press
 * on such a link opened nothing and said nothing. The notice names the failure
 * and shows the address itself as text with Copy link: a link would go back
 * through the hand-off that just failed (and could skip a check its first open
 * passed, such as the share site policy), so copying is the way on.
 *
 * One at a time: a newer failure replaces the shown link. It goes when the
 * person closes it. A plain browser has no bridge, so this renders nothing there.
 *
 * While a modal dialog is open the notice waits and shows once it closes: a
 * modal makes everything outside it inert, so a press on the notice would land
 * on the dialog's backdrop and close the dialog (cancelling a sign-in, losing a
 * share draft). The dialogs that open external pages show the link in place.
 */
export default function ExternalOpenFailedNotice() {
  const [url, setUrl] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const addressRef = useRef<HTMLDivElement>(null)
  const blocked = useModalOpen(url !== null)
  // A copy that worked says Copied; one that failed selects the address, so
  // the person can copy it by hand. A new failure starts over.
  const copy = async (value: string) => {
    if (await copyToClipboard(value)) {
      setCopied(true)
      return
    }
    const node = addressRef.current
    const selection = typeof window !== 'undefined' ? window.getSelection() : null
    if (node && selection) selection.selectAllChildren(node)
  }
  useEffect(() => {
    const subscribe = typeof window !== 'undefined' ? window.electronAPI?.onExternalOpenFailed : undefined
    if (!subscribe) return
    return subscribe(next => { setUrl(next); setCopied(false) })
  }, [])
  if (!url || blocked) return null
  return (
    <div className="fixed bottom-safe-offset-4 left-1/2 z-[120] w-[min(28rem,calc(100vw-max(2rem,var(--safe-area-x)+var(--safe-area-x))))] -translate-x-1/2 shadow-xl">
      {/* No hand-off: this notice floats over whatever page asked to open the
          link, and those hold unsaved state the hand-off's navigation would
          destroy: a Kiro sign-in in progress (leaving the dialog cancels the
          pending login), the company sign-in URL form, the share dialog's
          post text and edited card. */}
      <ErrorNotice
        message={i18nT(EDITOR_LINK_RE.test(url) ? 'components.externalOpenFailed.editor_title' : 'components.externalOpenFailed.title')}
        onDismiss={() => setUrl(null)}
        footer={<div ref={addressRef}><ShownLink url={url} plain testId="external-open-failed-url" /></div>}
        actions={(
          <button type="button" onClick={() => void copy(url)} data-testid="external-open-failed-copy">
            {copied ? i18nT('components.externalOpenFailed.copied') : i18nT('components.externalOpenFailed.copy')}
          </button>
        )}
        testId="external-open-failed"
      />
    </div>
  )
}
