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
      <div className={`font-body text-[13px] font-medium leading-5 break-words ${tone(block.bad, block.warn)}`}>{say(block.title)}</div>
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

export function Steps({ steps }: { steps: ReadingStep[] }) {
  return (
    <ol className="m-0 flex list-none flex-col gap-2.5 p-0">
      {steps.map((step, i) => (
        <li key={i} data-testid="approval-step">
          <Block block={step}>
            {step.notes?.map((note, n) => (
              <div key={n} className={`font-body text-[12px] leading-4 break-words ${tone(note.tone === 'bad', note.tone === 'warn')}`}>{say(note)}</div>
            ))}
            <Code step={step} />
            {/* What the script removes, above its code: the headline's risk always has a step in view. */}
            {step.scripts?.flatMap(s => s.blocks?.filter(b => b.bad) ?? []).flatMap(b => [b.title, ...(b.notes?.filter(n => n.tone === 'bad') ?? [])]).map((message, m) => (
              <div key={m} data-testid="approval-script-loss" className="pl-2 font-body text-[13px] font-medium leading-5 break-words text-danger">{say(message)}</div>
            ))}
            {step.scripts?.filter(s => s.blocks).map(script => (
              <Disclosure key={script.name} initiallyOpen label={i18nT('components.approvalReading.script_full', { name: showInvisible(script.name) })}>
                <div className="flex flex-col gap-2 border-l-2 border-border pl-2">
                  {script.blocks?.map((block, b) => (
                    <Block key={b} block={block}><CodeLines lines={block.lines} /></Block>
                  ))}
                </div>
              </Disclosure>
            ))}
          </Block>
        </li>
      ))}
    </ol>
  )
}
