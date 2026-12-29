import { useLayoutEffect, useRef, useState, type ClipboardEvent, type ReactNode } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { showInvisible } from '../../utils/invisibleText'
import { Btn } from '../ui'
import { CodeLines } from './CodeLines'
import type { ReadingBlock, ReadingStep } from './types'
import { say } from './words'

const tone = (bad?: boolean, warn?: boolean) => (bad ? 'text-danger' : warn ? 'text-warn-text' : 'text-text')

/** The button that opens and closes a part of the reading. */
function Toggle({ label, open, onToggle }: { label: string; open: boolean; onToggle: () => void }) {
  const Icon = open ? ChevronDown : ChevronRight
  return (
    // Loaded text only, so the offline guard lets it through.
    <Btn type="button" data-offline-local="" aria-expanded={open} onClick={onToggle} className="inline-flex items-start gap-1 self-start border-0 bg-transparent p-0 text-left font-body text-[12px] leading-5 text-accent hover:bg-transparent hover:underline">
      <Icon size={12} className="mt-1 shrink-0" /><span className="min-w-0 break-words">{label}</span>
    </Btn>
  )
}

export function Disclosure({ label, initiallyOpen = false, children }: { label: string; initiallyOpen?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(initiallyOpen)
  return (
    <div className="flex flex-col gap-1">
      <Toggle label={label} open={open} onToggle={() => setOpen(v => !v)} />
      {open && children}
    </div>
  )
}

/** A row of words and the code they are about: side by side where the card is
 *  wide enough, on one surface. Where it is not, the code goes under its words
 *  and only the code is boxed, so the two tell apart without being read. */
function Row({ warn, mark, own, lit, words, code }: { warn?: string; mark?: 'bad' | 'warn'; own?: boolean; lit?: boolean; words: ReactNode; code: ReactNode }) {
  return (
    <div data-warn={warn} data-mark={mark} data-lit={lit ? '' : undefined} className={`${lit ? '@[34rem]:bg-bg-hover ' : ''}flex flex-col gap-1.5 @[34rem]:px-3 @[34rem]:py-2.5 @[34rem]:hover:bg-bg-hover @[34rem]:focus-within:bg-bg-hover @[34rem]:grid @[34rem]:grid-cols-[minmax(0,27%)_minmax(0,1fr)] @[34rem]:gap-x-5`}>
      <div className="flex min-w-0 select-none flex-col items-start gap-1">{words}</div>
      <div data-testid="approval-code" data-command={own ? '' : undefined} className={`min-w-0 rounded-md border bg-[color-mix(in_srgb,black_5%,var(--bg))] px-2.5 py-2 @[34rem]:border-0 @[34rem]:bg-transparent @[34rem]:p-0 ${lit ? 'border-accent' : 'border-border'}`}>
        {/* A script's finding is marked on its own lines. */}
        {/* An amber tint reaches past a part's outline, the same on both sides; the code stays in place. */}
        <div className={mark === 'warn' ? '-mx-1.5 rounded-sm bg-[color-mix(in_srgb,var(--warn)_14%,transparent)] px-1.5' : ''}>{code}</div>
      </div>
    </div>
  )
}

function Words({ block }: { block: ReadingBlock }) {
  return (
    <>
      <div className={`font-body text-[13px] font-medium leading-5 break-words ${tone(block.bad, block.warn)}`}>{say(block.title)}</div>
      {block.notes?.map((note, n) => (
        <div key={n} className={`font-body text-[12px] leading-4 break-words ${tone(note.tone === 'bad', note.tone === 'warn')}`}>{say(note)}</div>
      ))}
    </>
  )
}

/** The amber line a block shows, if it has one. */
function warnOf(block: ReadingBlock): string | undefined {
  if (block.warn && !block.bad) return say(block.title)
  const note = block.notes?.find(n => n.tone === 'warn')
  return note && say(note)
}

/** What a step's script removes, each thing once. */
function scriptLosses(step: ReadingStep): string[] {
  // A teammate's copy has no script text: its red lines come on the step itself.
  const inBlocks = step.scripts?.flatMap(s => s.blocks?.filter(b => b.bad) ?? []).flatMap(b => [b.title, ...(b.notes?.filter(n => n.tone === 'bad') ?? [])]) ?? []
  const messages = [...inBlocks, ...(step.warnings ?? [])]
  const said = new Set([step.title, ...(step.notes ?? [])].map(say))
  return [...new Set(messages.map(say))].filter(loss => !said.has(loss))
}

/** Where a function set up in this step is used. Pointing at a use lights its row. */
function Uses({ uses, onPoint }: { uses: NonNullable<ReadingBlock['uses']>; onPoint: (step: number | null) => void }) {
  const words = 'font-body text-[12px] leading-4 text-text'
  if (uses.length === 0) return <div className={words}>{i18nT('components.approvalReading.used_none')}</div>
  const [first] = uses
  return (
    <div className="flex flex-col items-start gap-1">
      <div className={words}>{uses.length === 1 ? i18nT('components.approvalReading.used_below') : i18nT('components.approvalReading.used_times', { count: uses.length })}</div>
      {uses.length === 1 && (
        <code tabIndex={0} onMouseEnter={() => onPoint(first.step)} onMouseLeave={() => onPoint(null)} onFocus={() => onPoint(first.step)} onBlur={() => onPoint(null)} className="max-w-full cursor-default rounded-sm border-border font-mono text-[12px] break-all text-text @[34rem]:border @[34rem]:px-1">{showInvisible(first.text)}</code>
      )}
    </div>
  )
}

/** A script's text: its own rows, under the step that runs it. */
function Script({ name, blocks, open, onToggle }: { name: string; blocks: ReadingBlock[]; open: boolean; onToggle: () => void }) {
  const [lit, setLit] = useState<number | null>(null)
  const body = useRef<HTMLDivElement>(null)
  const was = useRef(open)
  // Opening a long script brings its marked line into view.
  useLayoutEffect(() => {
    if (open && !was.current) body.current?.querySelector('[data-mark="bad"], [data-mark="warn"]')?.scrollIntoView?.({ block: 'nearest' })
    was.current = open
  }, [open])
  return (
    <>
      <Toggle label={i18nT('components.approvalReading.script_full', { name: showInvisible(name) })} open={open} onToggle={onToggle} />
      {open && (
        <div ref={body} className="flex flex-col gap-4 pl-3 pt-1.5 @[34rem]:gap-0 @[34rem]:divide-y @[34rem]:divide-border @[34rem]:border-t @[34rem]:border-border @[34rem]:pl-0 @[34rem]:pt-0">
          {blocks.map((block, b) => (
            <Row key={b} mark={block.bad ? 'bad' : warnOf(block) ? 'warn' : undefined} warn={warnOf(block)} lit={lit === b} words={<><Words block={block} />{block.uses && <Uses uses={block.uses} onPoint={setLit} />}</>} code={<CodeLines lines={block.lines} />} />
          ))}
        </div>
      )}
    </>
  )
}

function Step({ step, lit, onPoint }: { step: ReadingStep; lit: boolean; onPoint: (step: number | null) => void }) {
  const [open, setOpen] = useState(false)
  const [shut, setShut] = useState<string[]>([])
  const item = useRef<HTMLLIElement>(null)
  /** Open the scripts and show the line that does it. */
  const point = () => {
    setShut([])
    requestAnimationFrame(() => item.current?.querySelector('[data-mark="bad"]')?.scrollIntoView?.({ block: 'nearest' }))
  }
  const losses = scriptLosses(step)
  // "Run script x" is not itself the loss; the red line under it says what is.
  const block = losses.length && step.title.k === 's.run_script' ? { ...step, bad: false } : step
  const [from, to] = step.fold ?? [0, -1]
  const folds = step.lines.some(l => l.n >= from && l.n <= to)
  const lines = folds && !open ? step.lines.filter(l => l.n < from || l.n > to) : step.lines
  return (
    <li ref={item} data-testid="approval-step" data-bad={step.bad ? losses[0] ?? say(step.title) : undefined} className="flex flex-col gap-1.5 @[34rem]:gap-0 @[34rem]:[&>button]:mx-3 @[34rem]:[&>button]:mb-2">
      <Row
        own
        lit={lit}
        warn={warnOf(block)}
        words={
          <>
            <Words block={block} />
            {step.uses && <Uses uses={step.uses} onPoint={onPoint} />}
            {/* Above the script: the headline's risk always has a step in view. */}
            {losses.map(loss => (
              <Btn key={loss} type="button" data-offline-local="" data-testid="approval-script-loss" onClick={point} className="self-start border-0 bg-transparent p-0 text-left font-body text-[13px] font-medium leading-5 break-words text-danger hover:bg-transparent hover:underline">{loss}</Btn>
            ))}
            {folds && <Toggle label={i18nT('components.approvalReading.code_full')} open={open} onToggle={() => setOpen(v => !v)} />}
          </>
        }
        code={<CodeLines lines={lines} />}
      />
      {step.scripts?.filter(s => s.blocks).map(script => (
        <Script key={script.name} name={script.name} blocks={script.blocks ?? []} open={!shut.includes(script.name)} onToggle={() => setShut(v => (v.includes(script.name) ? v.filter(n => n !== script.name) : [...v, script.name]))} />
      ))}
    </li>
  )
}

const solid = (text: string) => text.replace(/\s+/g, '')

/** Copying all of the command's code gives the command as sent, not the lines it is
 *  drawn on. A part of it copies as selected. */
function copyWhole(event: ClipboardEvent<HTMLElement>, command?: string) {
  if (!command) return
  const lines = event.currentTarget.querySelectorAll('[data-command] [data-testid="approval-line"]')
  const drawn = solid([...lines].map(l => l.textContent).join(''))
  if (!drawn || solid(window.getSelection()?.toString() ?? '') !== drawn) return
  event.clipboardData.setData('text/plain', command)
  event.preventDefault()
}

/** The steps, one row each. Narrow, they stand further apart than a step's words
 *  do from its code; wide, they share one surface. */
export function Steps({ steps, command }: { steps: ReadingStep[]; command?: string }) {
  const [lit, setLit] = useState<number | null>(null)
  return (
    <div className="@container" onCopy={e => copyWhole(e, command)}>
      <ol className="m-0 flex list-none flex-col gap-4 p-0 pt-3 @[34rem]:pt-0 @[34rem]:gap-0 @[34rem]:divide-y @[34rem]:divide-border @[34rem]:overflow-hidden @[34rem]:rounded-md @[34rem]:border @[34rem]:border-border @[34rem]:bg-[color-mix(in_srgb,black_5%,var(--bg))]">
        {steps.map((step, i) => (
          <Step key={i} step={step} lit={lit === i} onPoint={setLit} />
        ))}
      </ol>
    </div>
  )
}
