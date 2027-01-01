/**
 * A Subagents card's "Tool calls" list, one row per call, the newest followed.
 *
 * A collapsed row shows the label the main chat's tool row gives the same call
 * when it has no purpose (`rowLabel`); its hover text is the full title. Each row
 * opens in place and wraps its full title. On a managed run's card an
 * opened, finished row also shows the call's input and result (`ToolDetails`),
 * its duration, and a status other than `completed`, which also marks the
 * collapsed row. Those arrive on the call's `subagent_tool_result` frame; a row
 * opened without them (the frame never reached this client, or the card was
 * restored by a reload or after the run) reads them back once from
 * `GET /api/spawn/{id}`, and a failed read says so in the row with a Retry.
 * On a managed card that failed or was stopped the newest row opens by itself,
 * reading nothing, until the person opens or closes a row; a newer row takes its
 * place, so one row is open without a click.
 */
import { useEffect, useRef, useState } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { AlertCircle, ChevronRight, Loader as LoaderIcon, Wrench } from 'lucide-react'
import { api } from '../../api/client'
import Clickable from '../../components/Clickable'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { useSimplifiedToolNames } from '../../hooks/useSimplifiedToolNames'
import { useLanguage } from '../../i18n/LanguageProvider'
import { useAppDispatch } from '../../store'
import { fillSubagentToolCalls } from '../../store/chatSlice'
import type { SubagentActivity, SubagentToolCallRecord } from '../../types'
import { fmtDateFields, fmtElapsed } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { sanitizeLlmOutput } from '../../utils/sanitize'
import { deriveToolCallTitle, parseToolArgs } from '../../utils/toolCallTitle'
import { deriveShellSummary, pickToolLabel } from '../../utils/toolLabel'
import { toolRailColor } from '../../utils/toolRailColor'
import { isWaitToolTitle } from '../../utils/waitToolTitle'
import { ToolDetails } from './ToolDetails'

const RUNNING_PREFIX = /^Running: /

type ToolCall = NonNullable<SubagentActivity['toolCalls']>[number]

/** A finished call that did not complete: refused by its gate, cancelled, or failed. */
const didNotComplete = (c: ToolCall) => !!c.status && c.status !== 'completed'

function statusLabel(status: string): string {
  if (status === 'cancelled' || status === 'canceled') return i18nT('components.logEntry.cancelled')
  if (status === 'refused') return i18nT('pages.chat.noticeCard.blocked')
  // The run ended before the call did.
  if (status === 'unknown') return i18nT('pages.chat.activityViewer.call_not_finished')
  return i18nT('pages.chat.engineSubagentRecord.end_failed')
}

/** The label the main chat's tool row (`ToolCallLine`) gives this call when it
 *  has no purpose: the title derived from the call's own title, kind and input,
 *  picked under the "simplified tool names" setting, and for a shell command no
 *  template fits, its digest when that names two or more things. No project
 *  directory is passed, so a path reads as its parent and file. `title` keeps any
 *  `Running: ` prefix: without a kind it is the only sign of a shell call. */
function rowLabel(c: ToolCall, title: string, simplified: boolean, uiLang: string): string {
  const derived = deriveToolCallTitle({ title, kind: c.kind, rawInput: c.input })
  const label = pickToolLabel({ simplified, rawLabel: title, derivedTitle: derived.title, uiLang })
  if (!simplified || derived.derived || derived.kind !== 'execute') return label
  const digest = deriveShellSummary(derived.rawTitle, { bareCommand: true })
  return digest && (digest.includes(', ') || digest.includes(' → ')) ? digest : label
}

/** What a `wait` call waited on and for how long, from its own input: the
 *  arguments alone, or inside the harness's `{tool_id, arguments}` envelope.
 *  Empty for another tool, or when the input does not say both. */
function waitSummary(tool: string, input: string | undefined): string {
  if (!isWaitToolTitle(tool)) return ''
  const outer = parseToolArgs(input)
  const { seconds, reason } = parseToolArgs(outer?.arguments) ?? outer ?? {}
  if (typeof seconds !== 'number' || !(seconds > 0) || typeof reason !== 'string' || !reason.trim()) return ''
  return i18nT('pages.chat.activityViewer.wait_summary', { duration: fmtElapsed(seconds * 1000), reason: sanitizeLlmOutput(reason) })
}

function fmtTime(ts: number) {
  return fmtDateFields(ts, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

/** Each row's key, by call id, so a row dropped off the front by the cap does not
 *  hand its element, open state or failed read to the row that takes its index.
 *  The n-th repeat of an id is `dup:<n>:<id>`; a row with no id has only its index. */
function rowKeys(calls: readonly ToolCall[]): string[] {
  const seen = new Map<string, number>()
  return calls.map((c, i) => {
    if (!c.id) return `#${i}`
    const n = seen.get(c.id) ?? 0
    seen.set(c.id, n + 1)
    return n ? `dup:${n}:${c.id}` : `id:${c.id}`
  })
}

const withKey = (set: ReadonlySet<string>, key: string): ReadonlySet<string> => (set.has(key) ? set : new Set(set).add(key))

function withoutKey(set: ReadonlySet<string>, key: string): ReadonlySet<string> {
  if (!set.has(key)) return set
  const next = new Set(set)
  next.delete(key)
  return next
}

export function SubagentToolCalls({ a, slot, isRunning }: { a: SubagentActivity; slot: string; isRunning: boolean }) {
  const calls = a.toolCalls ?? []
  const dispatch = useAppDispatch()
  const reduceMotion = useReducedMotion()
  const simplified = useSimplifiedToolNames()
  const uiLang = useLanguage().resolved
  // Follow the newest call the way the output body does: stay pinned to the
  // bottom unless the user scrolled up to read an earlier one, or opened one.
  const listRef = useRef<HTMLOListElement>(null)
  const follow = useRef(true)
  // Rows scrolled out above the box are cut mid-line; fade that edge so the
  // cut reads as "more above" rather than a rendering fault.
  const [fadeTop, setFadeTop] = useState(false)
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set())
  // Rows whose read back failed, each drawn with a notice and a Retry.
  const [failed, setFailed] = useState<ReadonlySet<string>>(() => new Set())
  const asked = useRef(new Set<string>())
  const readBack = useRef<AbortController | null>(null)
  // Set by the person's first click on a row: no row opens by itself after it.
  const touched = useRef(false)
  useEffect(() => () => { readBack.current?.abort() }, [])
  const newestTool = calls[calls.length - 1]?.tool
  useEffect(() => {
    const el = listRef.current
    if (el && follow.current) el.scrollTop = el.scrollHeight
    if (el) setFadeTop(el.scrollTop > 0)
  }, [calls.length, newestTool])
  // Only a Crew-spawned run has a status read to fill a row from.
  const managed = !a.id.startsWith('native:') && !a.engine
  const keys = rowKeys(calls)
  // Fill the row *key* names from the run's status read. A read that failed, or
  // that has no row for this call, leaves it unasked: opening it again asks again.
  const readRow = (key: string, callId: string) => {
    asked.current.add(key)
    setFailed(prev => withoutKey(prev, key))
    readBack.current?.abort()
    const ctrl = readBack.current = new AbortController()
    api.spawnStatus(a.id, { signal: ctrl.signal })
      .then(d => {
        const rows: SubagentToolCallRecord[] = ctrl.signal.aborted ? [] : d.tool_calls ?? []
        if (rows.length) dispatch(fillSubagentToolCalls({ slot, id: a.id, calls: rows }))
        if (!rows.some(rec => rec.tool_call_id === callId)) asked.current.delete(key)
      })
      .catch(() => {
        asked.current.delete(key)
        if (!ctrl.signal.aborted) setFailed(prev => withKey(prev, key))
      })
  }
  const toggle = (key: string, c: ToolCall) => {
    touched.current = true
    const opening = !open.has(key)
    setOpen(prev => (opening ? withKey(prev, key) : withoutKey(prev, key)))
    if (!opening) return
    follow.current = false
    setFailed(prev => withoutKey(prev, key))
    if (!managed || !c.id || c.status || asked.current.has(key)) return
    readRow(key, c.id)
  }
  // A card that ended badly opens its newest row without a click: the call the run
  // died in or, when calls overlapped, one that can have finished. After a reload
  // the rows arrive later, with the status read.
  // It only opens: the call's own frame or the card's read fills the row.
  const endedBadly = managed && (a.status === 'error' || a.status === 'stopped')
  const newestKey = keys[keys.length - 1]
  // The row this opened last: a newer one takes its place, so one row is open without a click.
  const selfOpened = useRef<string | null>(null)
  useEffect(() => {
    if (!endedBadly || !newestKey || touched.current) return
    const before = selfOpened.current
    selfOpened.current = newestKey
    setOpen(prev => withKey(before && before !== newestKey ? withoutKey(prev, before) : prev, newestKey))
  }, [endedBadly, newestKey])
  // The detail grows under a list already scrolled to its end, so on a long run a
  // row that opened by itself is out of the box until this brings it back in. A
  // list the person scrolled up stays where they left it.
  const showNewest = () => {
    const el = listRef.current
    const row = el?.lastElementChild
    if (el && row instanceof HTMLElement && follow.current && !touched.current) el.scrollTop = row.offsetTop - el.offsetTop
  }
  if (!calls.length) return null
  // A row the cap dropped can stay in `open`; only a listed one makes the list tall.
  const anyOpen = keys.some(key => open.has(key))
  // `toolCount` is the backend's own count; the timeline is capped and can
  // miss frames the scale coalescer merged, so say how many it leaves out
  // instead of implying the list is the whole run. The count sits in the
  // heading, outside the scroller: the list follows the newest call, so a row
  // at its top would scroll away on exactly the long, capped runs it is for.
  const unlisted = Math.max(0, (a.toolCount ?? 0) - calls.length)
  const fade = fadeTop ? 'linear-gradient(to bottom,transparent,#000 24px)' : undefined
  return (
    <div className="px-3 pb-2" data-testid="subagent-tool-calls">
      <div className="text-[10px] text-muted/40 uppercase tracking-wider mb-1">
        {i18nT('pages.chat.activityViewer.tool_calls')}
        {unlisted > 0 && <span className="normal-case tracking-normal text-muted/70" data-testid="subagent-tool-calls-unlisted"> · {i18nT('pages.chat.activityViewer.tool_calls_not_listed', { count: unlisted })}</span>}
      </div>
      {/* The solid box stays put; only the inner scroller is masked, so the
          fade dims rows sliding out of view rather than the box's own edge. */}
      <div className="px-2.5 py-2 bg-bg rounded-md">
      <ol ref={listRef} onScroll={e => { const el = e.currentTarget; follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 8; setFadeTop(el.scrollTop > 0) }} data-fade-top={fadeTop || undefined} style={fade ? { maskImage: fade, WebkitMaskImage: fade } : undefined} className={`text-[12px] font-mono ${anyOpen ? 'max-h-[360px]' : 'max-h-[144px]'} overflow-y-auto space-y-0.5 list-none m-0 p-0`}>
        {calls.map((c, i) => {
          // A row with a status has its result: finished, even while the run goes on.
          const current = isRunning && i === calls.length - 1 && !c.status
          const tool = sanitizeLlmOutput(c.tool)
          // Native titles carry kiro-cli's "Running: " status prefix. It is
          // false on finished rows and redundant on the live one, which the
          // spinner, accent colour and aria-current already mark.
          const label = tool.replace(RUNNING_PREFIX, '')
          const key = keys[i]
          const isOpen = open.has(key)
          const shown = isOpen ? label : rowLabel(c, tool, simplified, uiLang).replace(RUNNING_PREFIX, '')
          const notCompleted = didNotComplete(c)
          const hasPayload = !!(c.input || c.output)
          const waited = isOpen ? waitSummary(tool, c.input) : ''
          const callId = c.id
          const readFailed = !!callId && failed.has(key)
          const hasDetail = hasPayload || notCompleted || typeof c.durationMs === 'number' || readFailed
          return (
            <li key={key} className={current ? 'text-accent' : isOpen ? 'text-text' : 'text-muted/70'} title={label} aria-current={current ? 'step' : undefined}>
              <Clickable
                aria-expanded={isOpen}
                onClick={e => { e?.stopPropagation(); toggle(key, c) }}
                className={`cursor-pointer rounded-sm hover:text-text ${isOpen ? 'whitespace-pre-wrap break-all' : 'truncate'}`}
              >
                <ChevronRight className={`lucide-inline transition-transform motion-reduce:transition-none ${isOpen ? 'rotate-90' : ''}`} aria-hidden="true" />{' '}
                {current
                  ? <LoaderIcon className="lucide-inline animate-spin" aria-hidden="true" />
                  : notCompleted
                    ? <span role="img" aria-label={statusLabel(c.status ?? '')} className="text-danger"><AlertCircle className="lucide-inline" aria-hidden="true" /></span>
                    : <Wrench className="lucide-inline" aria-hidden="true" />} {shown}
              </Clickable>
              <AnimatePresence initial={false}>
                {isOpen && hasDetail && (
                  <motion.div
                    key="detail"
                    initial={{ height: 0, opacity: 0 }}
                    animate={{ height: 'auto', opacity: 1 }}
                    onAnimationComplete={showNewest}
                    exit={{ height: 0, opacity: 0 }}
                    transition={reduceMotion ? { duration: 0 } : { duration: 0.2, ease: [0.4, 0.0, 0.2, 1] }}
                    style={{ overflow: 'hidden' }}
                  >
                    <div role="presentation" className="flex flex-col gap-1 pt-1 pb-1.5" onClick={e => e.stopPropagation()} data-testid="subagent-tool-call-detail">
                      {readFailed && callId && (
                        <span className="inline-flex flex-wrap items-center gap-2 font-body">
                          <ErrorNotice variant="inline" message={i18nT('pages.chat.activityViewer.output_load_failed')} askAgent />
                          <Btn type="button" className="px-2 py-0.5 text-[12px]" onClick={e => { e.stopPropagation(); readRow(key, callId) }}>{i18nT('pages.chat.activityViewer.retry')}</Btn>
                        </span>
                      )}
                      {(notCompleted || typeof c.durationMs === 'number' || waited) && (
                        <div className="flex flex-wrap gap-2 text-[11px] text-muted">
                          {notCompleted && <span className="text-danger">{statusLabel(c.status ?? '')}</span>}
                          {typeof c.durationMs === 'number' && <span>{i18nT('pages.chat.engineSubagentRecord.took', { duration: fmtElapsed(c.durationMs) })}</span>}
                          {waited && <span className="min-w-0 break-words">{waited}</span>}
                        </div>
                      )}
                      {hasPayload && (
                        <ToolDetails
                          purpose=""
                          pillLabel={label}
                          input={c.input ?? ''}
                          output={c.output ?? ''}
                          auto={false}
                          pending={false}
                          ts={0}
                          hasEntry
                          fmtTime={fmtTime}
                          barColor={toolRailColor({ isRejected: notCompleted, isAutoDenied: false, isDone: true, hasPendingPerm: false })}
                          layoutId={`subagent-tool-${a.id}-${key}`}
                          compact
                          flush
                        />
                      )}
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </li>
          )
        })}
      </ol>
      </div>
    </div>
  )
}
