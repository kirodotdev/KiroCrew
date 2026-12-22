/**
 * A tour of the page, in the dashboard's look or the app's own. Both exports are
 * read from the SDK namespace: a host below level 105 has neither.
 */
import * as sdk from '@kirocrew/app-sdk'
import type { GuideStepProps } from '@kirocrew/app-sdk'
import { Btn } from '@kirocrew/app-sdk/ui'
import { useState } from 'react'

const STEPS = [
  { target: 'summary', text: 'Start here. These numbers are your shift at a glance.' },
  { target: 'tickets', text: 'New tickets land at the top of this list.' },
  { target: 'issues', text: 'Issues assigned to you are here.' },
]

// At module level: a component made while rendering would remount on every render.
function Circle({ rect }: GuideStepProps) {
  const pad = 6
  return (
    <div style={{
      position: 'absolute',
      top: rect.top - pad,
      left: rect.left - pad,
      width: rect.width + 2 * pad,
      height: rect.height + 2 * pad,
      borderRadius: 24,
      border: '3px dashed var(--warn)',
      // Dims the rest of the page; the layer clips it to the page area.
      boxShadow: '0 0 0 9999px rgb(0 0 0 / 0.35)',
    }} />
  )
}

function Bubble({ text, step, total, next }: GuideStepProps) {
  return (
    <div className="rounded-3xl bg-card px-5 py-4 text-text" style={{ border: '3px dashed var(--warn)' }}>
      <p className="m-0 text-sm font-medium text-text-strong">{text}</p>
      <div className="mt-3 flex items-center justify-between gap-3">
        <span className="text-[12px] text-muted">{step} / {total}</span>
        <Btn primary onClick={next}>{step === total ? 'Done' : 'Next'}</Btn>
      </div>
    </div>
  )
}

const OWN_LOOK = { highlight: Circle, showStep: Bubble }

export default function Tour() {
  const [step, setStep] = useState<number | null>(null)
  const [own, setOwn] = useState(false)
  sdk.useGuideUi?.(own ? OWN_LOOK : {})
  if (!sdk.AppGuide) return null
  const start = (ownLook: boolean) => { setOwn(ownLook); setStep(0) }
  return (
    <div className="flex gap-2">
      <Btn onClick={() => start(false)}>Show me around</Btn>
      <Btn onClick={() => start(true)}>Show me around, our look</Btn>
      <sdk.AppGuide steps={STEPS} step={step} onStep={setStep} />
    </div>
  )
}
