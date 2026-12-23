/**
 * Settings -> Security -> How approvals work: an explainer of how Kiro Agent's
 * permission rules and Kiro Crew's approvals combine on one tool call.
 *
 * It tells eight fixed cases with hypothetical rules (`approvalFlow/model.ts`);
 * it reads none of the user's real rules and changes nothing. The figure is a
 * two-bench ball run (`approvalFlow/machine.ts`): one ball is one call, each part
 * is one layer, and at the result every part the call never reached steps down
 * a tone. Step, Play and Reset are buttons; the stage takes 1-8, arrows, Space,
 * Home and End. Under reduced motion every step is a jump to its final pose.
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useReducedMotion } from 'framer-motion'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import type { TFunction } from 'i18next'
import { SettingsSection } from '../../components/settings'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { MachineFigure } from './approvalFlow/MachineFigure'
import { buildFigure, partsOf, poseFor, type EngravedLabels } from './approvalFlow/machine'
import { CASES, MODES, SCOPES, type Case, type DecidedBy, type Part, type Result, type Step } from './approvalFlow/model'
import {
  CASE_BLURB_KEY, CASE_NAME_KEY, DECIDED_KEY, EDITION_KEY, MODE_KEY, MODE_SHORT_KEY, OUTCOME_KEY, PART_KEY,
  SCOPE_KEY, SCOPE_SHORT_KEY, STEP_KEY, TOOL_KEY,
} from './approvalFlow/strings'
import './approvalFlow/approvalFlow.css'

const RUNS = CASES.map(poseFor)
const DWELL_MS = 700

/** The parts list: numbered as on the bench, grouped by where they sit. */
const LEGEND: readonly { group: 'ka' | 'handoff' | 'crew'; parts: readonly Part[] }[] = [
  { group: 'ka', parts: ['hopper', 'rack', 'afmpin', 'beam', 'diverter', 'classifier', 'cupKaRun', 'cupKaRefused'] },
  { group: 'handoff', parts: ['chute'] },
  { group: 'crew', parts: ['latch', 'comb', 'sorter', 'press', 'reject', 'selector', 'final', 'cupCrewRun', 'cupCrewRefused', 'card'] },
]
const GROUP_KEY = {
  ka: 'pages.settings.securityPanel.approvalFlow.group.ka',
  handoff: 'pages.settings.securityPanel.approvalFlow.group.handoff',
  crew: 'pages.settings.securityPanel.approvalFlow.group.crew',
} as const
const reachedParts = (result: Result, step: number) =>
  new Set(result.steps.slice(0, step + 1).flatMap(s => partsOf(s.part)))

function engraved(t: TFunction): EngravedLabels {
  return {
    agentBench: t('pages.settings.securityPanel.approvalFlow.engraved.kiro_agent'),
    agentBenchSub: t('pages.settings.securityPanel.approvalFlow.engraved.kiro_agent_sub'),
    crewBench: t('pages.settings.securityPanel.approvalFlow.engraved.kiro_crew'),
    crewBenchSub: t('pages.settings.securityPanel.approvalFlow.engraved.kiro_crew_sub'),
    trust: t('pages.settings.securityPanel.approvalFlow.engraved.trust'),
    scope: Object.fromEntries(SCOPES.map(s => [s, t(SCOPE_SHORT_KEY[s])])) as EngravedLabels['scope'],
    mode: Object.fromEntries(MODES.map(m => [m, t(MODE_SHORT_KEY[m])])) as EngravedLabels['mode'],
    edition: { oss: t(EDITION_KEY.oss), lts: t(EDITION_KEY.lts) },
  }
}

function stepText(step: Step, c: Case): string {
  const v = step.vars ?? {}
  return i18nT(STEP_KEY[step.msg], {
    tool: i18nT(TOOL_KEY[c.tool.label]),
    rules: fmtList((v.rules ?? []).map(r => i18nT('pages.settings.securityPanel.approvalFlow.rule_item', { scope: i18nT(SCOPE_KEY[r.scope]), effect: r.effect }))),
    scope: v.scope ? i18nT(SCOPE_KEY[v.scope]) : '',
    effect: v.effect ?? '',
    mode: v.mode ? i18nT(MODE_KEY[v.mode]) : '',
  })
}

function decidedText(d: DecidedBy): string {
  return i18nT(DECIDED_KEY[d.kind], {
    scope: d.kind === 'scope' ? i18nT(SCOPE_KEY[d.scope]) : '',
    mode: d.kind === 'mode' || d.kind === 'hookAsk' ? i18nT(MODE_KEY[d.mode]) : '',
  })
}

const OUTCOME_TEXT = { runs: 'text-ok-text', refused: 'text-danger-text', card: 'text-info-text' } as const

export function ApprovalFlowSection() {
  const { t } = useTranslation()
  const reduced = useReducedMotion() ?? false
  const [ci, setCi] = useState(0)
  const [si, setSi] = useState(RUNS[0].poses.length - 1)
  const [animated, setAnimated] = useState(false)
  const [playing, setPlaying] = useState(false)
  // The pose the figure last finished drawing. Play advances only once the
  // figure reports the pose now asked for, so a request that changes nothing
  // (Reset twice, the selected case again) still counts as settled.
  const [settledKey, setSettledKey] = useState('')
  const [hover, setHover] = useState<Part | null>(null)

  const c = CASES[ci]
  const run = RUNS[ci]
  const last = run.poses.length - 1
  const poseKey = `${ci}:${si}`
  // Rebuilt per language (`t` changes with it): the engraved words are catalog strings.
  const markup = useMemo(() => buildFigure(engraved(t)), [t])

  const goTo = useCallback((next: number, animate: boolean) => {
    setAnimated(animate && !reduced)
    setSi(next)
  }, [reduced])

  const pick = (i: number) => {
    setCi(i)
    setPlaying(!reduced)
    setAnimated(false)
    setSi(reduced ? RUNS[i].poses.length - 1 : -1)
  }
  const stepForward = () => { setPlaying(false); if (si < last) goTo(si + 1, true) }
  const back = () => { setPlaying(false); goTo(Math.max(-1, si - 1), false) }
  const reset = () => { setPlaying(false); goTo(-1, false) }
  const toEnd = () => { setPlaying(false); goTo(last, false) }
  const togglePlay = () => {
    if (reduced) { toEnd(); return }
    if (playing) { setPlaying(false); return }
    if (si === last) goTo(-1, false)
    setPlaying(true)
  }

  // Play: once the figure settles on a step, wait, then take the next one.
  useEffect(() => {
    if (!playing || settledKey !== poseKey) return
    if (si >= last) { setPlaying(false); return }
    const timer = window.setTimeout(() => goTo(si + 1, true), DWELL_MS)
    return () => window.clearTimeout(timer)
  }, [playing, settledKey, poseKey, si, last, goTo])

  const onSettled = useCallback((key: string) => setSettledKey(key), [])

  // On a narrow screen the drawing scrolls sideways: keep the ball in view once
  // it settles, so a call that crosses to the Kiro Crew bench is not left offscreen.
  const scrollerRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const scroller = scrollerRef.current
    const ball = scroller?.querySelector('[data-ball]')
    if (!scroller || !ball || scroller.scrollWidth <= scroller.clientWidth) return
    const box = scroller.getBoundingClientRect()
    const at = ball.getBoundingClientRect()
    const left = scroller.scrollLeft + (at.left + at.width / 2) - (box.left + box.width / 2)
    scroller.scrollTo({ left, behavior: reduced ? 'auto' : 'smooth' })
  }, [settledKey, reduced])

  const onCaseKey = (e: React.KeyboardEvent<HTMLButtonElement>) => {
    const delta = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0
    if (!delta) return
    e.preventDefault()
    const next = (ci + delta + CASES.length) % CASES.length
    pick(next)
    e.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`[data-case="${next}"]`)?.focus()
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    let handled = true
    if (/^[1-8]$/.test(e.key)) pick(Number(e.key) - 1)
    else if (e.key === 'ArrowRight') stepForward()
    else if (e.key === 'ArrowLeft') back()
    else if (e.key === ' ' || e.key === 'Enter') togglePlay()
    else if (e.key === 'Home' || e.key === 'r' || e.key === 'R') reset()
    else if (e.key === 'End') toEnd()
    else handled = false
    if (handled) e.preventDefault()
  }

  const result = run.result
  const step = si >= 0 ? result.steps[si] : null
  const final = si === last
  const tool = i18nT(TOOL_KEY[c.tool.label])
  const mode = i18nT(MODE_KEY[c.mode])
  const edition = i18nT(EDITION_KEY[c.edition])
  const reached = reachedParts(result, si)
  const nowParts = step ? partsOf(step.part) : []

  const readout = hover && !playing
    ? i18nT(PART_KEY[hover])
    : !step
      ? i18nT('pages.settings.securityPanel.approvalFlow.readout_ready', { tool })
      : final
        ? i18nT('pages.settings.securityPanel.approvalFlow.readout_end', { outcome: i18nT(OUTCOME_KEY[result.outcome]), layer: decidedText(result.decidedBy) })
        : i18nT('pages.settings.securityPanel.approvalFlow.readout_step', { n: si + 1, total: result.steps.length, part: i18nT(PART_KEY[step.part]) })
  const live = step ? stepText(step, c) : i18nT(CASE_BLURB_KEY[c.id])

  return (
    <SettingsSection title={i18nT('pages.settings.securityPanel.approvalFlow.flow_title')}>
      <div className="flex flex-col gap-3 text-[13px] leading-relaxed text-muted max-w-[720px] mb-4">
        <p>{i18nT('pages.settings.securityPanel.approvalFlow.intro_engines')}</p>
        <p>{i18nT('pages.settings.securityPanel.approvalFlow.intro_ask')}</p>
        <p>{i18nT('pages.settings.securityPanel.approvalFlow.intro_strictest')}</p>
        <p>{i18nT('pages.settings.securityPanel.approvalFlow.intro_own_allow', { path: '~/.kiro/settings/permissions.yaml' })}</p>
      </div>

      {/* One single-choice control: which case to tell. Arrows move the choice. */}
      <div role="radiogroup" aria-label={i18nT('pages.settings.securityPanel.approvalFlow.cases_label')} className="flex flex-wrap gap-2 mb-3">
        {CASES.map((k, i) => (
          <Btn key={k.id} type="button" role="radio" aria-checked={i === ci} tabIndex={i === ci ? 0 : -1} data-case={i} onClick={() => pick(i)} onKeyDown={onCaseKey} className="font-mono gap-0 aria-checked:border-text-strong aria-checked:text-text-strong">
            <i className="not-italic text-muted mr-1.5">{i + 1}</i>{i18nT(CASE_NAME_KEY[k.id])}
          </Btn>
        ))}
      </div>
      <p className="text-[13px] text-muted mb-3 min-h-[1.6em]">
        <b className="font-medium text-text-strong">{i18nT(CASE_NAME_KEY[c.id])}.</b>{' '}
        {i18nT(CASE_BLURB_KEY[c.id])}{' '}
        <span className="opacity-80">{i18nT('pages.settings.securityPanel.approvalFlow.case_facts', { tool, mode, edition })}</span>
      </p>

      <figure className="m-0">
        <div
          // A slider over the steps: arrows move one step, and the readout is its
          // value text. Number keys, Space, Home and End are extra shortcuts.
          tabIndex={0}
          role="slider"
          aria-label={i18nT('pages.settings.securityPanel.approvalFlow.stage_label')}
          aria-valuemin={0}
          aria-valuemax={result.steps.length}
          aria-valuenow={si + 1}
          aria-valuetext={readout}
          onKeyDown={onKeyDown}
          className="relative bg-card ring-1 ring-border-strong px-3 sm:px-6 pt-12 pb-4 focus-visible:outline focus-visible:outline-1 focus-visible:outline-offset-4 focus-visible:outline-muted"
        >
          <div aria-hidden="true" className="pointer-events-none absolute inset-x-4 sm:inset-x-5 top-4 flex justify-between gap-4 font-mono text-[10.5px] leading-none tracking-[.04em] text-muted">
            <span className="text-text">{i18nT('pages.settings.securityPanel.approvalFlow.fig')}</span>
            <span className="uppercase tracking-[.1em] text-right">{i18nT('pages.settings.securityPanel.approvalFlow.title')}</span>
          </div>
          {/* Below 640px the drawing keeps a 640px floor and scrolls sideways:
              shrunk to a phone's width its engraved names would be unreadable. */}
          <div ref={scrollerRef} className="overflow-x-auto overscroll-x-contain">
            <div className="min-w-[640px]">
              <MachineFigure markup={markup} run={run} step={si} poseKey={poseKey} animated={animated} onSettled={onSettled} onHoverPart={setHover} />
            </div>
          </div>
          <div aria-hidden="true" className="mt-4 flex flex-wrap items-end justify-between gap-x-6 gap-y-2 font-mono text-[10.5px] leading-snug tracking-[.04em] text-muted">
            <span className="uppercase tracking-[.1em] hidden sm:block">{i18nT('pages.settings.securityPanel.approvalFlow.keys_hint')}</span>
            <span className="ml-auto text-right text-text tabular-nums">{readout}</span>
          </div>
        </div>
      </figure>

      {/* Two groups: the step pager (back / forward, arrows like pagination),
          then the two playback actions. */}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 mt-3">
        <div className="inline-flex" role="group" aria-label={i18nT('pages.settings.securityPanel.approvalFlow.controls.pager_label')}>
          <Btn type="button" className="px-2 rounded-r-none" onClick={back} disabled={si < 0} aria-label={i18nT('pages.settings.securityPanel.approvalFlow.controls.back_label')}>
            <ChevronLeft size={14} aria-hidden="true" />
          </Btn>
          <Btn type="button" className="px-2 rounded-l-none -ml-px" onClick={stepForward} disabled={si >= last} aria-label={i18nT('pages.settings.securityPanel.approvalFlow.controls.step_label')}>
            <ChevronRight size={14} aria-hidden="true" />
          </Btn>
        </div>
        <div className="inline-flex gap-2">
          <Btn type="button" className="aria-pressed:border-text-strong aria-pressed:text-text-strong" onClick={togglePlay} aria-pressed={playing}>
            {playing ? i18nT('pages.settings.securityPanel.approvalFlow.controls.pause') : i18nT('pages.settings.securityPanel.approvalFlow.controls.play')}
          </Btn>
          <Btn type="button" onClick={reset}>
            {i18nT('pages.settings.securityPanel.approvalFlow.controls.reset')}
          </Btn>
        </div>
      </div>

      <div className="grid gap-5 mt-4 text-[12.5px] leading-[1.55] text-muted">
        <section>
          <h3 className="font-mono text-[10.5px] leading-none tracking-[.1em] uppercase text-text font-normal mb-2">{i18nT('pages.settings.securityPanel.approvalFlow.trace_title')}</h3>
          <ol className="m-0 p-0 list-none">
            {si < 0 ? (
              <li className="grid grid-cols-[22px_1fr] gap-1.5 py-1 border-t border-border">
                <span className="font-mono">0</span>
                <span>{i18nT('pages.settings.securityPanel.approvalFlow.trace_ready', { tool, mode, edition })}</span>
              </li>
            ) : result.steps.slice(0, si + 1).map((s, i) => {
              const isEnd = !!s.outcome
              return (
                <li key={i} className="grid grid-cols-[22px_1fr] gap-1.5 py-1 border-t border-border">
                  <span className="font-mono">{i + 1}</span>
                  <span>
                    <b className={`font-medium ${isEnd ? OUTCOME_TEXT[result.outcome] : i === si ? 'text-text-strong' : 'text-text'}`}>{i18nT(PART_KEY[s.part])}</b>
                    {' · '}{stepText(s, c)}
                  </span>
                </li>
              )
            })}
          </ol>
        </section>
        <section>
          <h3 className="font-mono text-[10.5px] leading-none tracking-[.1em] uppercase text-text font-normal mb-2">{i18nT('pages.settings.securityPanel.approvalFlow.parts_title')}</h3>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-x-3.5 gap-y-1">
            {LEGEND.reduce<{ n: number; out: React.ReactNode[] }>((acc, col) => {
              acc.out.push(
                <div key={col.group} className="flex flex-col gap-0.5">
                  <span className="font-mono text-muted">{i18nT(GROUP_KEY[col.group])}</span>
                  {col.parts.map((p, j) => {
                    const idle = final && !reached.has(p)
                    const now = nowParts.includes(p)
                    return (
                      <span key={p} data-legend-part={p} className={`grid grid-cols-[22px_1fr] gap-1 ${idle ? 'opacity-45' : ''} ${now ? 'text-text-strong' : ''}`}>
                        <span className="font-mono text-muted">{acc.n + j + 1}</span>
                        {i18nT(PART_KEY[p])}
                      </span>
                    )
                  })}
                </div>,
              )
              acc.n += col.parts.length
              return acc
            }, { n: 0, out: [] }).out}
          </div>
        </section>
      </div>
      <div className="flex flex-col gap-1 text-[12px] text-muted mt-3 max-w-[720px]">
        <p>{i18nT('pages.settings.securityPanel.approvalFlow.footnote')}</p>
        <p>{i18nT('pages.settings.securityPanel.approvalFlow.footnote_not_shown')}</p>
      </div>
      <div className="sr-only" aria-live="polite">{live}</div>
    </SettingsSection>
  )
}
