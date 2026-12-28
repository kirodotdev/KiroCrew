/**
 * `OfficeDocPreview`, loaded with the first workbook or document the file
 * panel opens instead of with the dashboard. While it loads it shows the same
 * loading box the preview shows while it reads the file, so nothing jumps
 * between the two waits. A failed load keeps the panel's own preview (the
 * `fallback`) under its notice.
 */
import type { ComponentProps } from 'react'
import { i18nT } from '../i18n/t'
import { lazyRetry } from './lazyRetry'
import type { OfficeDocKind } from './officeDocRender'

const OfficeDocPreview = lazyRetry(async () => ({ default: (await import('./OfficeDocPreview')).OfficeDocPreview }), {
  layout: 'block',
  title: () => i18nT('components.linkPreview.load_failed'),
  scope: 'office-doc-preview',
})

/** The preview's box while nothing is drawn yet. */
export function OfficeDocLoading({ kind }: { kind: OfficeDocKind }) {
  return (
    <div className="absolute inset-0 flex items-center justify-center p-4">
      <div className="text-sm text-muted animate-pulse">
        {kind === 'xlsx'
          ? i18nT('components.fileRenderers.sheet_loading')
          : i18nT('components.fileRenderers.office_preview_loading')}
      </div>
    </div>
  )
}

export function LazyOfficeDocPreview(props: ComponentProps<typeof OfficeDocPreview>) {
  const loading = (
    <div className="h-full flex flex-col border border-border rounded-md bg-bg-elevated overflow-hidden">
      <div className="relative flex-1 min-h-0"><OfficeDocLoading kind={props.kind} /></div>
    </div>
  )
  // A failed load draws its notice beside the kept preview: the column puts the
  // notice on top and lets the preview fill the rest, so the notice stays in view.
  return (
    <div className="h-full flex flex-col">
      <OfficeDocPreview loading={loading} keepOnFailure={<div className="order-last flex-1 min-h-0">{props.fallback}</div>} {...props} />
    </div>
  )
}
