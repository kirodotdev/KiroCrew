import { useState, type ReactNode } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { showInvisible } from '../../utils/invisibleText'
import { Btn } from '../ui'
import { CodeLines } from './CodeLines'
import type { ReadingBlock, ReadingStep } from './types'
import { say } from './words'

const tone = (bad?: boolean, warn?: boolean) => (bad ? 'text-danger' : warn ? 'text-warn-text' : 'text-text')

export function Disclosure({ label, initiallyOpen = false, children }: { label: string; initiallyOpen?: boolean; children: ReactNode }) {
  const [open, setOpen] = useState(initiallyOpen)
  const Icon = open ? ChevronDown : ChevronRight
  return (
    <div className="flex flex-col gap-1">
      {/* Loaded text only, so the offline guard lets it through. */}
      <Btn type="button" data-offline-local="" aria-expanded={open} onClick={() => setOpen(v => !v)} className="inline-flex items-center gap-1 self-start border-0 bg-transparent p-0 font-body text-[12px] leading-4 text-accent hover:bg-transparent hover:underline">
        <Icon size={12} className="shrink-0" />{label}
      </Btn>
      {open && children}
    </div>
  )
}

/** A step's words stand outside its code, so they are never mistaken for it. */
function Block({ block, children }: { block: ReadingBlock; children?: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <div className={`pl-8 font-body text-[13px] font-medium leading-5 break-words ${tone(block.bad, block.warn)}`}>{say(block.title)}</div>
      {block.notes?.map((note, n) => (
        <div key={n} className={`pl-8 font-body text-[12px] leading-4 break-words ${tone(note.tone === 'bad', note.tone === 'warn')}`}>{say(note)}</div>
      ))}
      {children}
    </div>
  )
}

function Code({ step }: { step: ReadingStep }) {
  const [from, to] = step.fold ?? [0, -1]
  const folded = step.lines.filter(l => l.n >= from && l.n <= to)
  if (!folded.length) return <CodeLines lines={step.lines} />
  const before = step.lines.filter(l => l.n < from)
  const after = step.lines.filter(l => l.n > to)
  return (
    <>
      {before.length > 0 && <CodeLines lines={before} />}
      <Disclosure label={i18nT('components.approvalReading.code_full', { from: String(from), to: String(to) })}>
        <CodeLines lines={folded} />
      </Disclosure>
      {after.length > 0 && <CodeLines lines={after} />}
    </>
  )
}

/** What a step's script removes, each thing once. */
function scriptLosses(step: ReadingStep): string[] {
  const messages = step.scripts?.flatMap(s => s.blocks?.filter(b => b.bad) ?? []).flatMap(b => [b.title, ...(b.notes?.filter(n => n.tone === 'bad') ?? [])]) ?? []
  const said = new Set([step.title, ...(step.notes ?? [])].map(say))
  return [...new Set(messages.map(say))].filter(loss => !said.has(loss))
}

/** Every step on one code surface, a hairline between two. */
export function Steps({ steps }: { steps: ReadingStep[] }) {
  return (
    <ol className="m-0 flex list-none flex-col divide-y divide-border rounded-md border border-border bg-bg-elevated p-0">
      {steps.map((step, i) => {
        const losses = scriptLosses(step)
        // "Run script x" is not itself the loss; the red line under it says what is.
        const block = losses.length && step.title.k === 's.run_script' ? { ...step, bad: false } : step
        return (
        <li key={i} data-testid="approval-step" data-bad={step.bad ? losses[0] ?? say(step.title) : undefined} className="px-2 py-1.5">
          <Block block={block}>
            <Code step={step} />
            {/* Above the script: the headline's risk always has a step in view. */}
            {losses.map(loss => (
              <div key={loss} data-testid="approval-script-loss" className="pl-8 font-body text-[13px] font-medium leading-5 break-words text-danger">{loss}</div>
            ))}
            {step.scripts?.filter(s => s.blocks).map(script => (
              <Disclosure key={script.name} initiallyOpen label={i18nT('components.approvalReading.script_full', { name: showInvisible(script.name) })}>
                <div className="flex flex-col gap-2 pl-2">
                  {script.blocks?.map((block, b) => (
                    <Block key={b} block={block}><CodeLines lines={block.lines} /></Block>
                  ))}
                </div>
              </Disclosure>
            ))}
          </Block>
        </li>
        )
      })}
    </ol>
  )
}
