import { useEffect, useRef, useState } from 'react'
import { Check, Copy } from 'lucide-react'
import { i18nT } from '../i18n/t'
import { copyToClipboard } from '../utils/clipboard'
import Clickable from './Clickable'
import ErrorNotice from './ErrorNotice'
import HoverTip from './HoverTip'

/**
 * The signed-in account's user id, offered to copy the way the Kiro IDE's
 * account panel does: a "User ID" control that shows the id on hover and copies
 * it on click, so a user can hand the same id to support from either product.
 *
 * The label says "Copied" only after the clipboard write resolves. A failed
 * write says so in its own notice, with the hand-off when the host allows it
 * (`handoff` is the host's draft decision, as for the popup's other notices);
 * the next successful copy clears it.
 */
export default function AccountUserIdCopy({ userId, handoff = false, onClose }: {
  userId: string
  handoff?: boolean
  onClose?: () => void
}) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const resetTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(
    () => () => {
      if (resetTimer.current) clearTimeout(resetTimer.current)
    },
    [],
  )
  const handleCopy = async () => {
    if (resetTimer.current) clearTimeout(resetTimer.current)
    if (!(await copyToClipboard(userId))) {
      setState('failed')
      return
    }
    setState('copied')
    resetTimer.current = setTimeout(() => setState('idle'), 1500)
  }
  const copied = state === 'copied'
  return (
    <>
      <HoverTip label={<span className="font-mono">{userId}</span>}>
        <Clickable
          onClick={handleCopy}
          data-testid="kiro-account-user-id"
          aria-label={i18nT('components.kiroAccountModal.copy_user_id')}
          className="mt-2 inline-flex items-center gap-1 rounded text-[12px] text-muted underline underline-offset-2 hover:text-accent focus-ring-accent"
        >
          <span aria-live="polite">
            {copied ? i18nT('components.kiroAccountModal.user_id_copied') : i18nT('components.kiroAccountModal.user_id')}
          </span>
          {copied
            ? <Check className="lucide-inline text-ok" aria-hidden="true" />
            : <Copy className="lucide-inline" aria-hidden="true" />}
        </Clickable>
      </HoverTip>
      {state === 'failed' && (
        <ErrorNotice
          className="mt-2 w-full text-left"
          message={i18nT('components.kiroAccountModal.user_id_copy_failed')}
          askAgent={handoff}
          onHandoff={handoff ? onClose : undefined}
          testId="kiro-account-user-id-copy-error"
        />
      )}
    </>
  )
}
