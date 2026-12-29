import { useEffect, useState } from 'react'
import { Check, Copy } from 'lucide-react'

import ErrorNotice from '../../components/ErrorNotice'
import { Btn, IconButton } from '../../components/ui'
import { useScrollEdges } from '../../hooks/useScrollEdges'
import { i18nT } from '../../i18n/t'
import { copyCode, copyToClipboard } from '../../utils/clipboard'

/** The two read-only blocks a webhook secret and its request examples are shown in,
 *  shared by the Webhooks page and the Settings > Webhooks dialogs. */

/** How the last copy of *value* went, and what makes one. *write* is `copyCode` for runnable text. */
function useCopy(value: string, write = copyToClipboard) {
  const [copied, setCopied] = useState(false)
  const [failed, setFailed] = useState(false)
  const copy = async () => {
    const ok = await write(value)
    setCopied(ok)
    setFailed(!ok)
    if (ok) setTimeout(() => setCopied(false), 1500)
  }
  return { copied, failed, copy }
}

function CopyFailed() {
  // No hand-off: leaving would close the only view of a token that is shown once.
  return <ErrorNotice variant="inline" impact="partial" message={i18nT('components.redaction.copy_failed')} testId="webhook-copy-failed" />
}

/** A labelled button that copies *value*: a secret, or with *code* text to run. */
export function CopyButton({ value, label, code, testId }: { value: string; label: string; code?: boolean; testId?: string }) {
  const { copied, failed, copy } = useCopy(value, code ? copyCode : copyToClipboard)
  return (
    <>
      <Btn onClick={copy} data-testid={testId}>
        {copied ? <Check size={13} className="text-ok" /> : <Copy size={13} />} {label}
      </Btn>
      {failed && <CopyFailed />}
    </>
  )
}

/** One value on one line, scrolled sideways, with a copy button. */
export function CopyField({ value, label, mask }: { value: string; label: string; mask?: boolean }) {
  const { copied, failed, copy } = useCopy(value)
  const [attachEdges, edges, remeasure] = useScrollEdges<HTMLSpanElement>()
  useEffect(() => { remeasure() }, [value, mask, remeasure])
  return (
    <>
      <div className="flex items-center gap-2 bg-bg-elevated border border-border rounded-md pl-3 pr-1.5 py-1.5">
        {/* Wrapper for the edge cues: the fades anchor to this non-scrolling
            parent, not the scrolled span. from-bg-elevated matches the field. */}
        <div className="relative flex-1 min-w-0">
          <span ref={attachEdges} className={`block min-w-0 font-mono text-[12px] overflow-x-auto whitespace-nowrap scrollbar-none ${mask ? 'text-muted' : 'text-card-fg'}`}>
            {value}
          </span>
          {edges.left && (
            <div aria-hidden="true" data-testid="webhook-copyfield-cue-left" className="pointer-events-none absolute left-0 top-0 bottom-0 w-4 z-10 bg-gradient-to-r from-bg-elevated to-transparent" />
          )}
          {edges.right && (
            <div aria-hidden="true" data-testid="webhook-copyfield-cue-right" className="pointer-events-none absolute right-0 top-0 bottom-0 w-4 z-10 bg-gradient-to-l from-bg-elevated to-transparent" />
          )}
        </div>
        <IconButton aria-label={label} onClick={copy} title={label}>
          {copied ? <Check size={14} className="text-ok" /> : <Copy size={14} />}
        </IconButton>
      </div>
      {failed && <CopyFailed />}
    </>
  )
}

/** Runnable text, scrolled sideways. */
export function CodeBlock({ code, label }: { code: string; label: string }) {
  return (
    <pre className="bg-bg-elevated border border-border rounded-md px-3 py-2.5 font-mono text-[12px] leading-relaxed text-card-fg overflow-x-auto" aria-label={label}>
      {code}
    </pre>
  )
}
