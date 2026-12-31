// The drawn reading. ``ReadingView`` loads this when a card has a reading.
import { useState } from 'react'
import { i18nT } from '../../i18n/t'
import { showInvisible } from '../../utils/invisibleText'
import { useIsTouchDevice } from '../../hooks/useIsTouchDevice'
import { Btn } from '../ui'
import { Disclosure, Steps } from './Steps'
import { useReading } from './useReading'
import { MoreBelow } from './MoreBelow'
import { StepsBox } from './StepsBox'
import type { ReadingViewProps } from './ReadingView'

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

export default function ReadingBody({ id, args = '', title, foldSteps = false, fallback, meta, hostCues = false, metaRow = false, noHint = false, capSteps = false }: ReadingViewProps & { id: string }) {
  const reading = useReading(id)
  const [view, setView] = useState<'visual' | 'raw'>('visual')
  const touch = useIsTouchDevice()
  if (!reading) return <>{fallback}</>
  // Why the card is asking again: its Allow ran nothing.
  const asksAgain = reading.changed?.map(({ path, how }) => (
    <p key={path} role="alert" data-testid="approval-script-changed" className="m-0 font-body text-[13px] font-medium leading-5 break-words text-warn-text">
      {how === 'gone' ? i18nT('components.approvalReading.script_unreadable', { path: showInvisible(path) }) : how === 'unread' ? i18nT('components.approvalReading.script_gone', { path: showInvisible(path) }) : i18nT('components.approvalReading.script_changed', { path: showInvisible(path) })}
    </p>
  ))
  if (!reading.ok) {
    return (
      <>
        {asksAgain}
        <p className="m-0 font-body text-[12px] text-warn-text">{i18nT('components.approvalReading.raw_only')}</p>
        {fallback}
      </>
    )
  }
  // A background call's command comes as input. Only the one the reading shows is left out.
  const flat = (text: string) => text.replace(/\s+/g, '')
  // Input that is not an object is one row holding the command, under another name.
  const all = argRows(args).filter(([name, value]) => !((name === 'command' || value === args) && flat(value) === flat(reading.raw)))
  const extra = all.filter(([name, value]) => !(name === 'description' && value.trim() === title?.trim()))
  const tabs = [
    ['visual', i18nT('components.approvalReading.view_visual')],
    ['raw', i18nT('components.approvalReading.view_raw')],
  ] as const
  const list = <Steps steps={reading.steps} command={reading.command} />
  const steps = capSteps ? <StepsBox>{list}</StepsBox> : list
  return (
    <div data-testid="approval-reading" className="relative flex flex-col gap-2 text-left">
      {asksAgain}
      <div className="@container" data-reading-head=""><div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {meta && <p data-testid="approval-meta" className={`m-0 min-w-0 font-body text-[12px] leading-4 text-muted break-words select-none ${metaRow ? 'basis-full' : ''}`}>{meta}</p>}
        {view === 'visual' && !noHint && (
          <p className={`m-0 font-body text-[11px] leading-4 text-muted [@media(max-height:500px)]:hidden ${metaRow || !meta ? 'min-w-0 flex-auto' : 'order-last min-w-0 basis-full @[34rem]:order-none @[34rem]:basis-auto'}`}>
            {touch ? i18nT('components.approvalReading.hint_tap') : i18nT('components.approvalReading.hint_hover')}
          </p>
        )}
        <div role="group" aria-label={i18nT('components.approvalReading.view_label')} className="ml-auto inline-flex shrink-0 rounded-md border border-border p-0.5">
          {tabs.map(([name, label]) => (
            <Btn key={name} type="button" data-offline-local="" aria-pressed={view === name} onClick={() => setView(name)} className={`rounded border-0 px-2.5 py-0.5 font-body text-[12px] ${view === name ? 'bg-bg-hover text-text' : 'bg-transparent text-muted'}`}>{label}</Btn>
          ))}
        </div>
      </div></div>
      {view === 'raw' ? (
        <pre data-testid="approval-raw" className={capSteps ? `${RAW_CLASS} max-h-[45vh] overflow-y-auto` : RAW_CLASS}>{showInvisible([reading.raw, ...all.map(([name, value]) => `${name}: ${value}`)].join('\n'))}</pre>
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
          {/* A loss, or a part with no description, keeps its steps in view. */}
          {foldSteps && !reading.losses.length && !reading.unchecked && !reading.changed ? <Disclosure label={i18nT('components.approvalReading.steps_show')}>{steps}</Disclosure> : steps}
        </>
      )}
      {!hostCues && !capSteps && <MoreBelow />}
    </div>
  )
}

