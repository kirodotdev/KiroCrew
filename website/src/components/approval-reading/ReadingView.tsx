import { useState, type ReactNode } from 'react'
import { i18nT } from '../../i18n/t'
import { showInvisible } from '../../utils/invisibleText'
import { useIsTouchDevice } from '../../hooks/useIsTouchDevice'
import { Btn } from '../ui'
import { Disclosure, Steps } from './Steps'
import { useReading } from './useReading'
import { MoreBelow } from './MoreBelow'
import { headline, riskText, whyText } from './words'

export interface ReadingViewProps {
  /** The reading's id, or none when this card has none. */
  id?: string
  /** A background request relayed onto another screen. */
  relayed?: boolean
  /** Start with the steps closed (the compact request cards). */
  foldSteps?: boolean
  /** The command as sent: shown while there is no reading to draw. */
  fallback: ReactNode
  /** The host already says when there is more below. */
  hostCues?: boolean
}

const RAW_CLASS = 'm-0 whitespace-pre-wrap break-words rounded-md border border-border bg-bg-elevated px-2.5 py-2 font-mono text-[12px] leading-5 text-text'

function Loaded({ id, relayed = false, foldSteps = false, fallback, hostCues = false }: ReadingViewProps & { id: string }) {
  const reading = useReading(id)
  const [view, setView] = useState<'visual' | 'raw'>('visual')
  const touch = useIsTouchDevice()
  if (!reading) return <>{fallback}</>
  if (!reading.ok) {
    return (
      <>
        <p className="m-0 font-body text-[12px] text-warn-text">{i18nT('components.approvalReading.raw_only')}</p>
        {fallback}
      </>
    )
  }
  const rows = [
    [i18nT('components.approvalReading.owner'), i18nT('components.approvalReading.owner_unknown')],
    [i18nT('components.approvalReading.risk'), riskText(reading)],
    [i18nT('components.approvalReading.why_asked'), whyText(reading.why, relayed)],
  ]
  const tabs = [
    ['visual', i18nT('components.approvalReading.view_visual')],
    ['raw', i18nT('components.approvalReading.view_raw')],
  ] as const
  const steps = <Steps steps={reading.steps} />
  return (
    <div data-testid="approval-reading" className="relative flex flex-col gap-2 text-left">
      <div data-testid="approval-headline" className={`font-body text-[16px] font-semibold leading-6 break-words ${reading.losses.length ? 'text-danger' : 'text-text'}`}>{headline(reading)}</div>
      <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 font-body text-[12px] leading-5">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-muted">{label}</dt>
            <dd className="m-0 min-w-0 whitespace-pre-line break-words text-text">{value}</dd>
          </div>
        ))}
      </dl>
      <div role="group" aria-label={i18nT('components.approvalReading.view_label')} className="inline-flex self-start rounded-md border border-border p-0.5">
        {tabs.map(([name, label]) => (
          <Btn key={name} type="button" data-offline-local="" aria-pressed={view === name} onClick={() => setView(name)} className={`rounded border-0 px-2.5 py-0.5 font-body text-[12px] ${view === name ? 'bg-bg-hover text-text' : 'bg-transparent text-muted'}`}>{label}</Btn>
        ))}
      </div>
      {view === 'raw' ? (
        <pre data-testid="approval-raw" className={RAW_CLASS}>{showInvisible(reading.raw)}</pre>
      ) : (
        <>
          <p className="m-0 font-body text-[11px] leading-4 text-muted">
            {touch ? i18nT('components.approvalReading.hint_tap') : i18nT('components.approvalReading.hint_hover')}
          </p>
          {/* A title that names a loss keeps its steps in view. */}
          {foldSteps && !reading.losses.length ? <Disclosure label={i18nT('components.approvalReading.steps_show')}>{steps}</Disclosure> : steps}
          <p className="m-0 font-body text-[11px] leading-4 text-muted">{i18nT('components.approvalReading.path_note')}</p>
        </>
      )}
      {!hostCues && <MoreBelow />}
    </div>
  )
}

export function ReadingView(props: ReadingViewProps) {
  return props.id ? <Loaded {...props} id={props.id} /> : <>{props.fallback}</>
}
