/**
 * The file panel's preview of a workbook (.xlsx / .xlsm) or a document (.docx)
 * as Office draws it: fills, borders, number formats, merges, charts and
 * pictures for a workbook, laid-out pages for a document (officeDocRender.ts,
 * @silurus/ooxml, read-only).
 *
 * When the browser cannot draw the file, the panel shows `fallback` in the same
 * place: the grid or text preview the panel had before. A file whose text the
 * screen would redact (403 `content_redacted`) shows it under a notice that
 * says why, since the redacted preview alone looks like a full one. Any other
 * refusal (a relayed pane, which the route is deny-listed for, answers 404) is
 * a standing answer, so the fallback comes with no notice. A request that fails for a
 * reason that can pass (5xx, `file_busy`, the network) or a file the viewer
 * cannot open shows a notice above the fallback, with Retry and the hand-off.
 * A file whose text the screen could not read whole (422 `unreadable_deck`,
 * for example a workbook past the screen's size budget) gets the same answer
 * on every try, so its notice says why and offers no Retry.
 */
import { memo, useEffect, useRef, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'

import { i18nT } from '../i18n/t'
import { fmtNumber } from '../i18n/format'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { fileOfficeDeckUrl } from '../utils/fileReadUrl'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'
import type { MountedOfficeDoc, OfficeDocKind } from './officeDocRender'

/** The zoom slider's range; the viewers clamp to their own limits too. */
const ZOOM_MIN = 0.25
const ZOOM_MAX = 3
/** A side panel fits a Letter or A4 page at about half size, which draws body
 *  text near 6 px. A document opens at its fit, but never below this; a wider
 *  page then scrolls sideways under a fade on the cut edge. */
const DOC_MIN_SCALE = 0.75

/** Which edges of the viewer's scroll host hide more page, for `.edge-fade-x`. */
function scrollEdges(host: HTMLElement): { left: boolean; right: boolean } {
  for (const el of host.querySelectorAll<HTMLElement>('*')) {
    if (el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== 'visible') {
      return { left: el.scrollLeft > 1, right: el.scrollLeft + el.clientWidth < el.scrollWidth - 1 }
    }
  }
  return { left: false, right: false }
}

export const OfficeDocPreview = memo(function OfficeDocPreview({ filePath, kind, fallback, footer }: {
  filePath: string
  kind: OfficeDocKind
  fallback: ReactNode
  /** Pinned under the drawn file, as the fallback pins its own (the Open / Download card). */
  footer?: ReactNode
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const hostRef = useRef<HTMLDivElement>(null)
  // 'redacted' / 'unreadable': a standing refusal the fallback shows under a
  // notice that says why, with no Retry (the same bytes get the same answer);
  // null: any other refusal (4xx), shown with no notice.
  const bytesQuery = useQuery<ArrayBuffer | 'redacted' | 'unreadable' | null>({
    queryKey: ['office-doc-bytes', filePath],
    queryFn: async ({ signal }) => {
      const res = await fetch(fileOfficeDeckUrl(filePath), { signal })
      if (res.ok) return await res.arrayBuffer()
      const body = await res.json().catch(() => null) as { code?: string } | null
      // The screen could not read the text whole (over its size budget, or
      // unparsable): the same bytes always get this answer.
      if (body?.code === 'unreadable_deck') return 'unreadable'
      if (body?.code === 'content_redacted') return 'redacted'
      if (res.status >= 400 && res.status < 500) return null
      throw new Error(body?.code ?? String(res.status))
    },
    // A reopened file must show its current contents, and the bytes are only
    // needed while this panel shows them.
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
    retry: false,
  })
  const bytes = bytesQuery.data instanceof ArrayBuffer ? bytesQuery.data : bytesQuery.data === undefined ? undefined : null
  const [drawn, setDrawn] = useState<{ bytes: ArrayBuffer; viewer: MountedOfficeDoc | null } | null>(null)
  const [scale, setScale] = useState(1)

  useEffect(() => {
    if (!bytes) return
    const ctrl = new AbortController()
    let mounted: MountedOfficeDoc | null = null
    void (async () => {
      const { mountOfficeDoc } = await import('./officeDocRender')
      const host = hostRef.current
      if (!host) throw new Error('preview host is gone')
      // mountOfficeDoc destroys its viewer itself when the signal aborts first.
      mounted = await mountOfficeDoc(host, bytes, kind, ctrl.signal, setScale)
      if (kind === 'docx' && mounted.getScale() < DOC_MIN_SCALE) await mounted.setScale(DOC_MIN_SCALE)
      setScale(mounted.getScale())
      setDrawn({ bytes, viewer: mounted })
    })().catch(() => {
      if (!ctrl.signal.aborted) setDrawn({ bytes, viewer: null })
    })
    return () => {
      ctrl.abort()
      mounted?.destroy()
    }
  }, [bytes, kind])

  const settled = bytes && drawn?.bytes === bytes ? drawn : null
  const [edges, setEdges] = useState({ left: false, right: false })
  const hasViewer = !!settled?.viewer
  useEffect(() => {
    const host = hostRef.current
    if (!host || !hasViewer) return
    const update = () => setEdges(scrollEdges(host))
    const frame = requestAnimationFrame(update)
    // A scroll event does not bubble; capture hears the viewer's own scroll host.
    host.addEventListener('scroll', update, true)
    return () => { cancelAnimationFrame(frame); host.removeEventListener('scroll', update, true) }
  }, [hasViewer, scale])
  const failed = bytesQuery.isError || (settled !== null && settled.viewer === null)
  if (bytesQuery.data === 'redacted' || bytesQuery.data === 'unreadable') {
    const redacted = bytesQuery.data === 'redacted'
    return (
      <div className="h-full flex flex-col">
        <div className="shrink-0 pb-2" data-testid={redacted ? 'office-doc-redacted' : 'office-doc-unreadable'}>
          <ErrorNotice
            impact="partial"
            message={redacted
              ? i18nT('components.fileRenderers.office_doc_content_redacted')
              : i18nT('components.fileRenderers.office_doc_unreadable')}
            askAgent
          />
        </div>
        <div className="flex-1 min-h-0">{fallback}</div>
      </div>
    )
  }
  if (bytes === null) return <>{fallback}</>
  if (failed) {
    return (
      <div className="h-full flex flex-col">
        <div className="shrink-0 pb-2" data-testid="office-doc-draw-failed">
          <ErrorNotice
            message={i18nT('components.fileRenderers.office_doc_draw_failed')}
            askAgent
            actions={(
              <Btn type="button" onClick={() => { setDrawn(null); void bytesQuery.refetch() }}>
                {i18nT('components.fileRenderers.office_doc_retry')}
              </Btn>
            )}
          />
        </div>
        <div className="flex-1 min-h-0">{fallback}</div>
      </div>
    )
  }
  const viewer = settled?.viewer ?? null
  return (
    <div className="h-full flex flex-col border border-border rounded-md bg-bg-elevated overflow-hidden">
      <div className="relative flex-1 min-h-0">
        {/* The viewer owns everything inside this element; React adds nothing to it. */}
        <div
          key={`${kind}:${filePath}`}
          ref={hostRef}
          data-testid="office-doc-preview"
          data-fade-left={edges.left ? '' : undefined}
          data-fade-right={edges.right ? '' : undefined}
          className={`absolute inset-0 edge-fade-x ${viewer ? '' : 'invisible'}`}
        />
        {!viewer && (
          <div className="absolute inset-0 flex items-center justify-center p-4">
            <div className="text-sm text-muted animate-pulse">
              {kind === 'xlsx'
                ? i18nT('components.fileRenderers.sheet_loading')
                : i18nT('components.fileRenderers.office_preview_loading')}
            </div>
          </div>
        )}
      </div>
      {viewer && kind === 'docx' && (
        // A workbook draws its own zoom slider; a document does not.
        <div className="shrink-0 flex items-center justify-center gap-2 border-t border-border px-3 py-1 bg-bg" data-testid="office-doc-zoom">
          <input
            type="range"
            min={ZOOM_MIN}
            max={ZOOM_MAX}
            step={0.05}
            value={scale}
            aria-label={i18nT('components.fileRenderers.office_doc_zoom')}
            aria-valuetext={fmtNumber(scale, { style: 'percent', maximumFractionDigits: 0 })}
            className="w-32 accent-accent cursor-pointer"
            onChange={e => { void viewer.setScale(Number(e.currentTarget.value)) }}
          />
          <span className="text-xs text-text tabular-nums w-12 text-center">
            {fmtNumber(scale, { style: 'percent', maximumFractionDigits: 0 })}
          </span>
          <Btn type="button" className="px-2 py-0.5 text-xs" onClick={() => { void viewer.fitWidth() }}>
            {i18nT('components.fileRenderers.office_doc_fit_width')}
          </Btn>
        </div>
      )}
      {footer && viewer && <div className="border-t border-border p-3 bg-bg shrink-0">{footer}</div>}
    </div>
  )
})
