import { i18nT } from '../../i18n/t'
import { fmtBytes } from '../../i18n/format'
import { showInvisible } from '../../utils/invisibleText'
import { pathBasename } from '../../utils/pathBasename'
import type { Preview } from './preview'

const NOTE = 'block text-muted'
const LINE = 'block truncate whitespace-pre font-mono text-[11px] leading-4'

/** What the popover of a path shows. `data` is unset while the read is running. */
export function PreviewBody({ path, wrote, data }: { path: string; wrote?: boolean; data?: Preview }) {
  if (!data) return <span className={NOTE}>{i18nT('components.approvalReading.preview_loading')}</span>
  if (data.type === 'missing') return <span className="block">{i18nT('components.approvalReading.preview_missing')}</span>
  if (data.type === 'refused') return <span className="block">{i18nT('components.approvalReading.preview_refused')}</span>
  const size = data.type === 'dir'
    ? i18nT(data.more ? 'components.approvalReading.preview_items_more' : 'components.approvalReading.preview_items', { count: data.total })
    : data.size === undefined ? '' : fmtBytes(data.size)
  return (
    <>
      <span className="flex items-baseline gap-2">
        <span className="min-w-0 break-all font-medium">{showInvisible(pathBasename(path) || path)}</span>
        {size && <span className="shrink-0 text-muted">{size}</span>}
      </span>
      {wrote && <span className={NOTE}>{i18nT('components.approvalReading.preview_current')}</span>}
      {data.type === 'image' && <img src={data.src} alt="" className="mt-1 max-h-32 max-w-full rounded" />}
      {data.type === 'binary' && <span className={NOTE}>{i18nT('components.approvalReading.preview_binary')}</span>}
      {data.type === 'file' && (data.lines.length === 0
        ? <span className={NOTE}>{i18nT('components.approvalReading.preview_empty')}</span>
        : <span className="mt-1 block">{data.lines.map((line, i) => <span key={i} className={LINE}>{showInvisible(line) || ' '}</span>)}</span>)}
      {data.type === 'dir' && (
        <>
          <span className="mt-1 block">{data.names.map(name => <span key={name} className={LINE}>{showInvisible(name)}</span>)}</span>
          {data.total > data.names.length && <span className={NOTE}>…</span>}
          {/* The listing leaves these out, and a delete does not. */}
          <span className={NOTE}>{i18nT('components.approvalReading.preview_hidden_note')}</span>
        </>
      )}
    </>
  )
}
