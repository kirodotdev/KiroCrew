import { useState, type ReactNode } from 'react'
import { i18nT } from '../../i18n/t'
import { showInvisible } from '../../utils/invisibleText'
import { useIsTouchDevice } from '../../hooks/useIsTouchDevice'
import { Btn } from '../ui'
import { Disclosure, Steps } from './Steps'
import { useReading } from './useReading'
import { MoreBelow } from './MoreBelow'

export interface ReadingViewProps {
  /** The reading's id, or none when this card has none. */
  id?: string
  /** The call's other arguments, as JSON or as the text that came. */
  args?: string
  /** The card's heading: a `description` that only repeats it gets no row. */
  title?: string
  /** The host already shows that not all was read. */
  hostSaysUnchecked?: boolean
  /** Start with the steps closed (the compact request cards). */
  foldSteps?: boolean
  /** The command as sent: shown while there is no reading to draw. */
  fallback: ReactNode
  /** The host already says when there is more below. */
  hostCues?: boolean
}

const RAW_CLASS = 'm-0 whitespace-pre-wrap break-words rounded-md border border-border bg-bg-elevated px-2.5 py-2 font-mono text-[12px] leading-5 text-text'

/** Each argument by name, or the whole text when it is not an object. */
function argRows(args: string): [string, string][] {
  if (!args) return []
  try {
    const parsed: unknown = JSON.parse(args)
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return Object.entries(parsed).map(([name, value]) => [name, typeof value === 'string' ? value : JSON.stringify(value)])
    }
  } catch {
    // Not JSON: shown as it came.
  }
  return [[i18nT('components.chatInput.approval_input_label'), args]]
}

function Loaded({ id, args = '', title, hostSaysUnchecked = false, foldSteps = false, fallback, hostCues = false }: ReadingViewProps & { id: string }) {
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
  // A background call's command comes as input. Only the one the reading shows is left out.
  const flat = (text: string) => text.replace(/\s+/g, '')
  const all = argRows(args).filter(([name, value]) => !(name === 'command' && flat(value) === flat(reading.raw)))
  const extra = all.filter(([name, value]) => !(name === 'description' && value.trim() === title?.trim()))
  const tabs = [
    ['visual', i18nT('components.approvalReading.view_visual')],
    ['raw', i18nT('components.approvalReading.view_raw')],
  ] as const
  const steps = <Steps steps={reading.steps} />
  return (
    <div data-testid="approval-reading" className="relative flex flex-col gap-2 text-left">
      {/* A loss shows as its red step and the red button; only what was not read gets a line. */}
      {reading.unchecked && !hostSaysUnchecked && (
        <p data-testid="approval-unchecked" className="m-0 font-body text-[12px] leading-5 text-warn-text">{i18nT('components.approvalReading.risk_unchecked')}</p>
      )}
      <div className="flex items-center gap-2">
        {view === 'visual' && (
          <p className="m-0 min-w-0 font-body text-[11px] leading-4 text-muted [@media(max-height:500px)]:hidden">
            {touch ? i18nT('components.approvalReading.hint_tap') : i18nT('components.approvalReading.hint_hover')}
          </p>
        )}
        <div role="group" aria-label={i18nT('components.approvalReading.view_label')} className="ml-auto inline-flex shrink-0 rounded-md border border-border p-0.5">
          {tabs.map(([name, label]) => (
            <Btn key={name} type="button" data-offline-local="" aria-pressed={view === name} onClick={() => setView(name)} className={`rounded border-0 px-2.5 py-0.5 font-body text-[12px] ${view === name ? 'bg-bg-hover text-text' : 'bg-transparent text-muted'}`}>{label}</Btn>
          ))}
        </div>
      </div>
      {view === 'raw' ? (
        <pre data-testid="approval-raw" className={RAW_CLASS}>{showInvisible([reading.raw, ...all.map(([name, value]) => `${name}: ${value}`)].join('\n'))}</pre>
      ) : (
        <>
          {extra.length > 0 && (
            <dl data-testid="approval-args" className="m-0 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 font-mono text-[12px] leading-5">
              {extra.map(([name, value]) => (
                <div key={name} className="contents">
                  <dt className="text-muted">{showInvisible(name)}</dt>
                  <dd className="m-0 min-w-0 whitespace-pre-wrap break-words text-text">{showInvisible(value)}</dd>
                </div>
              ))}
            </dl>
          )}
          {/* A title that names a loss keeps its steps in view. */}
          {foldSteps && !reading.losses.length ? <Disclosure label={i18nT('components.approvalReading.steps_show')}>{steps}</Disclosure> : steps}
        </>
      )}
      {!hostCues && <MoreBelow />}
    </div>
  )
}

export function ReadingView(props: ReadingViewProps) {
  return props.id ? <Loaded {...props} id={props.id} /> : <>{props.fallback}</>
}
