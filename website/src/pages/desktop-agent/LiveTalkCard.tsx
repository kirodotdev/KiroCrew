import { useEffect, useRef, useState, type MutableRefObject } from 'react'
import { AlertTriangle, AudioLines, Bell, Check, ChevronDown, CircleHelp, ExternalLink, Loader2, MessagesSquare, MousePointerClick, Pause, Square, X, type LucideIcon } from 'lucide-react'
import { Btn } from '../../components/ui'
import { api } from '../../api/client'
import type { LiveLine, LiveTalk, LiveTask, TaskState } from '../../lib/liveConversation'
import { forwardToMain } from '../../utils/filePopout'
import { isMissingSlotError } from '../../utils/thunkError'
import { getProductName } from '../../i18n'
import { i18nT } from '../../i18n/t'

const STATE: Readonly<Record<TaskState, { icon: LucideIcon; tone: string; key: string }>> = {
  running: { icon: Loader2, tone: 'text-accent', key: 'desktopAgent.panel.status_working' },
  job: { icon: Loader2, tone: 'text-accent', key: 'desktopAgent.panel.status_working' },
  permission: { icon: Bell, tone: 'text-accent', key: 'desktopAgent.panel.card_needs_ok' },
  question: { icon: CircleHelp, tone: 'text-accent', key: 'desktopAgent.panel.card_has_question' },
  paused: { icon: Pause, tone: 'text-warn-text', key: 'desktopAgent.panel.status_paused' },
  finished: { icon: Check, tone: 'text-ok-text', key: 'desktopAgent.panel.status_done' },
  failed: { icon: AlertTriangle, tone: 'text-danger-text', key: 'desktopAgent.panel.step_not_done' },
  stopped: { icon: Square, tone: 'text-muted', key: 'desktopAgent.panel.status_stopped' },
  closed: { icon: X, tone: 'text-muted', key: 'pages.chatSidebar.closed' },
}
const UNKNOWN = { icon: MessagesSquare, tone: 'text-muted', key: '' }

/** What a task still is once nobody tells of it any more. */
const OVER: ReadonlySet<TaskState> = new Set(['finished', 'failed', 'stopped', 'closed'])

/** The tasks of a conversation, the newest first. A press opens a task's chat (*onOpen*). *told*: the
 *  gateway still tells of them. Without it a task that was not over has its name only. */
export function TalkTasks({ tasks, told, onOpen }: { tasks: readonly LiveTask[]; told: boolean; onOpen: (task: LiveTask) => void }) {
  if (tasks.length === 0) return null
  return (
    <ul className="m-0 flex list-none flex-col gap-0.5 p-0" data-testid="live-talk-tasks">
      {tasks.toReversed().map(task => {
        const known = told || OVER.has(task.state)
        const { icon: Icon, tone, key } = known ? STATE[task.state] : UNKNOWN
        const state = known ? i18nT(key) : ''
        return (
          <li key={task.id}>
            <Btn
              type="button"
              onClick={() => onOpen(task)}
              disabled={task.state === 'closed'}
              aria-label={known ? i18nT('desktopAgent.talk.open_task', { name: task.name, state }) : undefined}
              className="flex w-full min-w-0 items-center gap-1.5 rounded-lg border-none bg-transparent px-1.5 py-1 text-start text-[12px] font-normal text-text hover:bg-bg-hover disabled:opacity-100"
              data-testid="live-talk-task"
              data-state={known ? task.state : 'unknown'}
            >
              <Icon size={12} className={`shrink-0 ${tone} ${Icon === Loader2 ? 'animate-spin motion-reduce:animate-none' : ''}`} aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate">{task.name}</span>
              {known && <span className="shrink-0 text-muted">{state}</span>}
              {task.state !== 'closed' && <ExternalLink size={11} className="shrink-0 text-muted" aria-hidden="true" />}
            </Btn>
          </li>
        )
      })}
    </ul>
  )
}

/** What was said, oldest first, in a box of its own that stays at its end as more comes. Not a live
 *  region: the voice says it. */
export function TalkLines({ lines, className = '' }: { lines: readonly LiveLine[]; className?: string }) {
  const box = useRef<HTMLDivElement>(null)
  const atEnd = useRef(true)
  useEffect(() => {
    const el = box.current
    if (el && atEnd.current) el.scrollTop = el.scrollHeight
  }, [lines])
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- a scrolled box takes the arrow keys
    <div ref={box} role="group" tabIndex={0} aria-label={i18nT('desktopAgent.talk.transcript')} className={`flex flex-col gap-1.5 overflow-y-auto text-[12px] leading-4 ${className}`} onScroll={e => { const el = e.currentTarget; atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < 8 }} data-testid="live-talk-lines">
      {lines.map(line => (
        <p key={line.id} className="m-0 [overflow-wrap:anywhere]" data-who={line.who}>
          <span className="me-1 font-medium text-muted">{line.who === 'person' ? i18nT('pages.chat.pins.you') : getProductName()}</span>
          <span className={line.who === 'person' ? 'text-text-strong' : 'text-text'}>{line.text}</span>
          {line.cut && <span className="ms-1 text-muted">{i18nT('desktopAgent.talk.cut')}</span>}
        </p>
      ))}
    </div>
  )
}

/** In the row while the voice talks by itself, where Reading aloud stands for a reply. */
export function TalkingWords() {
  return (
    <>
      <AudioLines size={14} className="shrink-0 text-accent" aria-hidden="true" />
      <span aria-hidden="true" className="min-w-0 truncate text-[14px] text-text-strong" data-testid="live-talk-talking">{i18nT('desktopAgent.talk.talking')}</span>
    </>
  )
}

/** Under the panel's row, while the person points at it: the tasks the voice started, and, on a
 *  press, what was said. Nothing while nothing was said. *card*: a card waits above it and needs the
 *  room for its answer, so what was said is not shown then. *row*: the row above says already what is
 *  left to the person. *presses*: how many tasks were pressed,
 *  which the page keeps, since this goes with the pointer while an earlier press is still answered. */
export function LiveTalkCard({ said, row, told, card, presses }: { said: LiveTalk | null; row: boolean; told: boolean; card: boolean; presses: MutableRefObject<number> }) {
  const [open, setOpen] = useState(false)
  /** The conversations a press did not find any more: closed, or another one is in their chat. */
  const [gone, setGone] = useState<readonly string[]>([])
  /** Opens a task's chat in the main window, alone in its view: the panel's own keeps its one chat.
   *  Only while it still shows that conversation: asked here for a tab of its own, which opens when
   *  no main window answers, and again by the main window as it switches. */
  const openInMain = async ({ slot, identity }: LiveTask) => {
    const press = ++presses.current
    try {
      await api.chatSlotPage(slot, 1, undefined, identity)
    } catch (error) {
      if (isMissingSlotError(error)) { setGone(ids => [...ids, identity]); return }
      // What else failed is told where the chat opens.
    }
    // The last press wins, also when an earlier one is answered after it.
    if (press === presses.current) forwardToMain({ path: '/chat', slotKey: slot, slotIdentity: identity, leaveSplit: true })
  }
  const lines = card ? [] : said?.lines ?? []
  const left = !row && said?.left
  const paused = !row && !left && said?.paused
  if (!said || (lines.length === 0 && said.tasks.length === 0 && !left && !paused)) return null
  return (
    <div className="flex w-full min-w-68 shrink-0 flex-col gap-1 border-t border-border px-2.5 py-1.5" data-testid="live-talk">
      {left && (
        <p className="m-0 flex items-start gap-1.5 px-1.5 py-1 text-[12px] leading-4 text-text-strong" data-testid="live-talk-left">
          <MousePointerClick size={12} className="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
          <span className="min-w-0 [overflow-wrap:anywhere]">{i18nT('desktopAgent.talk.left', { name: left, app: said.leftIn })}</span>
        </p>
      )}
      {paused && (
        <p className="m-0 flex items-start gap-1.5 px-1.5 py-1 text-[12px] leading-4 text-text-strong" data-testid="live-talk-paused">
          <Pause size={12} className="mt-0.5 shrink-0 text-warn-text" aria-hidden="true" />
          <span className="min-w-0 [overflow-wrap:anywhere]">{i18nT('desktopAgent.talk.paused', { app: paused })}</span>
        </p>
      )}
      <TalkTasks tasks={said.tasks.slice(-3).map(task => (gone.includes(task.identity) ? { ...task, state: 'closed' } : task))} told={told} onOpen={task => { void openInMain(task) }} />
      {lines.length > 0 && (
        <>
          <Btn
            type="button"
            onClick={() => setOpen(!open)}
            aria-expanded={open}
            className="flex w-full items-center gap-1.5 rounded-lg border-none bg-transparent px-1.5 py-1 text-start text-[12px] font-normal text-muted hover:bg-bg-hover hover:text-text"
            data-testid="live-talk-toggle"
          >
            <MessagesSquare size={12} className="shrink-0" aria-hidden="true" />
            <span className="flex-1">{i18nT('desktopAgent.talk.transcript')}</span>
            <ChevronDown size={12} className={`shrink-0 ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
          </Btn>
          {open && <TalkLines lines={lines} className="max-h-32 px-1.5 pb-1" />}
        </>
      )}
    </div>
  )
}
