/** Copy controls for the setup dialog: one value per row, or many at once. */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Check, Copy } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { useCopyAck } from '../../components/FilePathMenu'
import { Btn, IconButton, Textarea } from '../../components/ui'
import { copyToClipboard } from '../../utils/clipboard'

/** `copied` for a moment after a copy. `failed` stays until a later copy works or
 *  the user dismisses it. */
function useCopy(value: string) {
  const [failed, setFailed] = useState(false)
  const { copyStatus, copyPath } = useCopyAck(value, async () => {
    const ok = await copyToClipboard(value)
    setFailed(!ok)
    return ok
  })
  return { copied: copyStatus === 'copied', copy: () => { void copyPath() }, failed, clear: () => setFailed(false) }
}

/** No hand-off: it opens the chat and drops what is typed in the dialog. */
function CopyFailed({ onDismiss }: { onDismiss: () => void }) {
  const { t } = useTranslation()
  return (
    <ErrorNotice variant="inline" askAgent={false} message={t('pages.connectionsPage.copy_failed')} onDismiss={onDismiss} className="mt-1" />
  )
}

/** A value the user types into the provider's own form: its name, the value, and
 *  one press to copy it. A phone puts the name above, so the address has room. */
export function CopyRow({ label, value }: { label: string; value: string }) {
  const { t } = useTranslation()
  const { copied, copy, failed, clear } = useCopy(value)
  return (
    <div className="border-t border-border px-3 py-1.5 text-[13px] first:border-t-0">
      <div className="flex items-center gap-3">
        <div className="flex min-w-0 flex-1 flex-col sm:flex-row sm:items-center sm:gap-3">
          <span className="shrink-0 text-muted sm:w-28">{label}</span>
          <code className="min-w-0 select-all truncate font-mono text-[12px] text-text sm:flex-1" title={value}>{value}</code>
        </div>
        <span className="sr-only" aria-live="polite">{copied ? t('pages.settings.connectionsPanel.copied') : ''}</span>
        <IconButton aria-label={t('pages.connectionsPage.copy_value', { label })} onClick={copy}>
          {copied ? <Check size={14} className="text-ok-text" aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
        </IconButton>
      </div>
      {failed && <CopyFailed onDismiss={clear} />}
    </div>
  )
}

export function CopyRows({ rows }: { rows: { label: string; value: string }[] }) {
  return (
    <div className="mb-3 overflow-hidden rounded-lg border border-border">
      {rows.map(row => <CopyRow key={row.label} {...row} />)}
    </div>
  )
}

/** One press for a whole block: a manifest, or every redirect address. The block is
 *  shown only when the browser refuses the copy, to be selected by hand. */
export function CopyButton({ label, value, disabled }: { label: string; value: string; disabled?: boolean }) {
  const { t } = useTranslation()
  const { copied, copy, failed, clear } = useCopy(value)
  return (
    <>
      <Btn onClick={copy} disabled={disabled}>
        {copied ? <Check size={13} className="text-ok-text" aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
        <span aria-live="polite">{copied ? t('pages.settings.connectionsPanel.copied') : label}</span>
      </Btn>
      {failed && (
        <div className="basis-full">
          <CopyFailed onDismiss={clear} />
          <Textarea readOnly value={value} aria-label={t('pages.connectionsPage.copy_failed')} spellCheck={false}
            onFocus={event => event.currentTarget.select()} className="mt-1.5 w-full font-mono text-[12px]" />
        </div>
      )}
    </>
  )
}
