import React, { useState, useCallback, useEffect, useRef, type RefObject } from 'react'
import { Circle, Pause, MessageSquare, X, Check, AlertTriangle } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { useAppDispatch } from '../store'
import { switchSlot } from '../store/chatSlice'
import { api } from '../api/client'
import { ApiError, isTerminalApprovalRefusal, noPendingApprovalError } from '../api/apiError'
import { approvalGoneKey } from '../types/approvalTarget'
import { reportForError } from '../utils/errorReport'
import { alreadyResolvedDecision, settledElsewhereLine } from '../components/chat-input/sharedDecision'
import { sendTurn } from '../chat-core/transport/sendTurn'
import type { AgentSource } from './useAgentSync'
import { useImeGuard } from './useImeGuard'
import { KIRO_GHOST_PIXELS } from './sceneText'
import ErrorNotice from '../components/ErrorNotice'
import { sliceCodePoints } from '../utils/codePoints'
import { pollWhileVisible } from '../lib/pollWhileVisible'

import { i18nT } from '../i18n/t'
import { errMessage } from '../utils/thunkError'
/** Minimal agent shape for hit-testing — all scene agent types satisfy this */
export interface SceneAgent {
  id: string; name: string; x: number; y: number; running: boolean; detail: string
  kind: 'slot' | 'cron' | 'spawn'
  /** Scene accent color for this agent, used by the popover mini avatar */
  color?: string
}

/** Tiny pixel Kiro ghost used as the popover's agent identity marker */
function MiniGhost({ color }: { color: string }) {
  const ref = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const cv = ref.current
    const ctx = cv?.getContext('2d')
    if (!cv || !ctx) return
    ctx.clearRect(0, 0, 24, 28)
    ctx.fillStyle = color
    KIRO_GHOST_PIXELS.forEach((row, y) => {
      for (let x = 0; x < row.length; x++) if (row[x] === '#') ctx.fillRect(x, y, 1, 1)
    })
    ctx.fillStyle = '#14141e'
    ctx.fillRect(11, 8, 3, 4)
    ctx.fillRect(17, 8, 3, 4)
  }, [color])
  return <canvas ref={ref} width={24} height={28} style={{ width: 18, height: 21, imageRendering: 'pixelated', flexShrink: 0 }} aria-hidden />
}

export interface SceneTooltipTheme {
  active: string   // e.g. "Grinding PRs"
  idle: string     // e.g. "Waiting for CR approval"
}

interface TooltipState {
  x: number; y: number; agent: SceneAgent
}

interface ThreadMessage { role: string; content: string }

interface ThreadViewState {
  x: number; y: number; agent: SceneAgent
  loading: boolean
  messages: ThreadMessage[]
  error: boolean
}

/** Derive the agent's true state line from its kind, running flag, and detail. */
export function agentStatusLine(agent: SceneAgent): string {
  const detail = agent.detail ? ` · ${agent.detail}` : ''
  switch (agent.kind) {
    case 'cron':
      return agent.running ? i18nT('hooks.useSceneInteraction.cron_running') : i18nT('hooks.useSceneInteraction.cron', { detail })
    case 'spawn':
      return i18nT('hooks.useSceneInteraction.subagent', { detail })
    default:
      return (agent.running ? i18nT('hooks.useSceneInteraction.working') : i18nT('hooks.useSceneInteraction.idle')) + detail
  }
}

/** Truncate a message preview to a single tooltip-friendly line. */
export function messagePreview(text: string, max = 64): string {
  const flat = text.replace(/\s+/g, ' ').trim()
  if (flat.length <= max) return flat
  return sliceCodePoints(flat, 0, max - 1) + '…'
}

const THREAD_VIEW_MESSAGES = 8

/** The notice for a failed scene approval decide, in the words the chat card,
 *  feed and detail panel use for the same failure: the refusal sentence for an
 *  approval that is gone, else the server's own reason, else the hedged copy
 *  for a press that got no response. */
function approvalFailureText(err: unknown): string {
  // A click that lost the race to another collaborator says how it ended.
  const settled = alreadyResolvedDecision(err)
  if (settled) return settledElsewhereLine(settled)
  if (isTerminalApprovalRefusal(err)) return i18nT('components.approvalCard.approval_no_longer_pending') as string
  if (err instanceof ApiError && err.message) {
    return i18nT('components.approvalCard.decision_not_recorded_error', { error: err.message }) as string
  }
  return i18nT('components.approvalCard.decision_failed') as string
}

/** Streaming-bookkeeping roles the main chat filters out of history */
const THREAD_SKIP_ROLES = new Set(['chunk', 'done'])

/** Clean raw slot history for the mini thread: drop streaming roles and
 *  collapse consecutive duplicates (a streamed chunk + its persisted final). */
function cleanThread(msgs: ThreadMessage[]): ThreadMessage[] {
  const out: ThreadMessage[] = []
  for (const m of msgs) {
    if (THREAD_SKIP_ROLES.has(m.role)) continue
    const prev = out[out.length - 1]
    if (prev && prev.role === m.role && prev.content === m.content) continue
    out.push(m)
  }
  return out.slice(-THREAD_VIEW_MESSAGES)
}

/**
 * Shared tooltip + mini thread view for all Worlds scenes.
 * Hover shows true state (+ real last message when sources are provided).
 * Clicking a chat-slot agent opens a mini thread popover with recent messages
 * and an "Open chat" action.
 * @param canvasRef - ref to the pixel canvas element
 * @param agentsRef - ref to the scene's agent array
 * @param W - scene width in logical pixels
 * @param H - scene height in logical pixels
 * @param theme - scene-specific tooltip messages
 * @param hitRadius - hit-test radius in logical pixels (default 10)
 * @param extraLine - optional scene-specific tooltip line
 * @param sources - live AgentSource list (enables last-message tooltip line)
 */
export function useSceneInteraction(
  canvasRef: RefObject<HTMLCanvasElement | null>,
  agentsRef: RefObject<SceneAgent[]>,
  W: number, H: number,
  theme: SceneTooltipTheme,
  hitRadius = 10,
  extraLine?: (agent: SceneAgent) => React.ReactNode,
  sources?: AgentSource[],
) {
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  const ime = useImeGuard()
  const [tooltip, setTooltip] = useState<TooltipState | null>(null)
  const [threadView, setThreadView] = useState<ThreadViewState | null>(null)
  const sourcesRef = useRef<AgentSource[] | undefined>(sources)
  sourcesRef.current = sources
  const popoverRef = useRef<HTMLDivElement | null>(null)

  const getAgentAt = useCallback((e: React.MouseEvent<HTMLCanvasElement>) => {
    const cv = canvasRef.current
    if (!cv) return undefined
    const rect = cv.getBoundingClientRect()
    const mx = (e.clientX - rect.left) / rect.width * W
    const my = (e.clientY - rect.top) / rect.height * H
    return agentsRef.current?.find(a => Math.abs(a.x - mx) < hitRadius && Math.abs(a.y - my) < hitRadius)
  }, [canvasRef, agentsRef, W, H, hitRadius])

  const onMouseMove = useCallback((e: React.MouseEvent<HTMLCanvasElement>) => {
    const a = getAgentAt(e)
    if (a) {
      const rect = canvasRef.current?.getBoundingClientRect()
      if (!rect) return
      setTooltip({ x: e.clientX - rect.left + 12, y: e.clientY - rect.top - 50, agent: a })
    } else {
      setTooltip(null)
    }
  }, [getAgentAt, canvasRef])

  const onMouseLeave = useCallback(() => setTooltip(null), [])

  const openChat = useCallback((agent: SceneAgent) => {
    const slotKey = agent.id.replace(/^slot-/, '')
    dispatch(switchSlot({ key: slotKey, announceOnMissing: true, gesture: true }))
    navigate('/chat')
  }, [dispatch, navigate])

  const onClick = useCallback((e: React.MouseEvent<HTMLCanvasElement>) => {
    const a = getAgentAt(e)
    if (!a || a.kind !== 'slot') {
      setThreadView(null)
      return
    }
    const rect = canvasRef.current?.getBoundingClientRect()
    if (!rect) return
    // Toggle off when clicking the same agent
    if (threadView && threadView.agent.id === a.id) {
      setThreadView(null)
      return
    }
    const px = Math.min(e.clientX - rect.left + 12, rect.width - 280)
    const py = Math.min(Math.max(e.clientY - rect.top - 60, 8), rect.height - 200)
    setTooltip(null)
    setThreadView({ x: Math.max(8, px), y: py, agent: a, loading: true, messages: [], error: false })
    const slotKey = a.id.replace(/^slot-/, '')
    api.chatSlotDetail(slotKey, THREAD_VIEW_MESSAGES * 3)
      .then((d: { messages?: ThreadMessage[] }) => {
        setThreadView(tv => tv && tv.agent.id === a.id
          ? { ...tv, loading: false, messages: cleanThread(d.messages || []) }
          : tv)
      })
      .catch(() => {
        setThreadView(tv => tv && tv.agent.id === a.id ? { ...tv, loading: false, error: true } : tv)
      })
  }, [getAgentAt, canvasRef, threadView])

  // Dismiss the thread view on outside click or Escape
  useEffect(() => {
    if (!threadView) return
    const onPointerDown = (ev: PointerEvent) => {
      const el = popoverRef.current
      if (el && ev.target instanceof Node && !el.contains(ev.target) && ev.target !== canvasRef.current) {
        setThreadView(null)
      }
    }
    const onKey = (ev: KeyboardEvent) => { if (ev.key === 'Escape') setThreadView(null) }
    document.addEventListener('pointerdown', onPointerDown, true)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true)
      document.removeEventListener('keydown', onKey)
    }
  }, [threadView, canvasRef])

  // Live refresh: poll the thread while the popover is open so agent
  // responses appear without reopening. Recently-sent messages that the
  // server hasn't persisted yet are re-appended to avoid flicker.
  const threadAgentId = threadView?.agent.id
  const lastSentRef = useRef<{ slotKey: string; content: string; at: number } | null>(null)
  const messagesEndRef = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    if (!threadAgentId || !threadAgentId.startsWith('slot-')) return
    const slotKey = threadAgentId.replace(/^slot-/, '')
    const refresh = () => {
      api.chatSlotDetail(slotKey, THREAD_VIEW_MESSAGES * 3)
        .then((d: { messages?: ThreadMessage[] }) => {
          setThreadView(tv => {
            if (!tv || tv.agent.id !== threadAgentId) return tv
            let msgs = cleanThread(d.messages || [])
            const sent = lastSentRef.current
            if (sent && sent.slotKey === slotKey && Date.now() - sent.at < 8000 && !msgs.some(m => m.role === 'user' && m.content === sent.content)) {
              msgs = [...msgs, { role: 'user', content: sent.content }].slice(-THREAD_VIEW_MESSAGES)
            }
            return { ...tv, loading: false, messages: msgs }
          })
        })
        .catch(() => {})
    }
    return pollWhileVisible(refresh, 2000)
  }, [threadAgentId])

  // Keep the mini thread pinned to the newest message
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ block: 'nearest' })
  }, [threadView?.messages.length, threadView?.loading])

  const sourceFor = (agent: SceneAgent): AgentSource | undefined =>
    sourcesRef.current?.find(s => s.id === agent.id)

  const [draft, setDraft] = useState('')
  const [sendState, setSendState] = useState<'idle' | 'sending' | 'sent' | 'failed'>('idle')
  // The server's own explanation for a refused send ('' when none — the
  // transport-reject path has no body). Rendered as a visible status line
  // under the composer so the scene surface keeps the reason the App path
  // already surfaces.
  const [sendFailReason, setSendFailReason] = useState('')
  // A failed send is framed "Send failed: <reason>"; an UNCONFIRMED one is not a
  // failure claim and renders its own copy unwrapped (the same distinction
  // ChatPage draws with its warn-tone notice).
  const [sendUnconfirmed, setSendUnconfirmed] = useState(false)
  /** A send that FAILED (refused / never left) -- the state the Retry treatment is for. */
  const sendFailedHard = sendState === 'failed' && !sendUnconfirmed
  const [approvalState, setApprovalState] = useState<'idle' | 'resolving' | 'failed'>('idle')
  // The caught decide failure itself, kept so its notice can say WHICH failure
  // it was (a refusal for an approval that is gone, the server's own reason, or
  // no response) and hand its structured report to ErrorNotice.
  const [approvalError, setApprovalError] = useState<unknown>(null)
  // The request a terminal refusal said is gone (`approvalGoneKey`): its
  // Approve/Deny are withdrawn, as on every other surface, so the notice
  // below is not contradicted by live buttons. A later request, even one
  // reusing the id, has another key and keeps its buttons.
  const [goneApprovalKey, setGoneApprovalKey] = useState<string | null>(null)
  // The request a failed decide was for. The failure notice shows only while
  // that same request is still the agent's pending approval: once it is
  // answered elsewhere or expires, or the next one arrives, the notice would
  // describe a press on a request that is no longer on screen.
  const [failedApprovalKey, setFailedApprovalKey] = useState<string | null>(null)
  // Which agent the composer state (draft + sendState) belongs to RIGHT NOW,
  // and a GENERATION for that binding. `sendToAgent` is deliberately
  // dependency-free, so it reads both through refs: a send outcome that lands
  // after the popover retargeted — or after the SAME agent's popover was
  // closed and reopened, which the id alone cannot distinguish — must not
  // write into the new composer. Every reset below bumps the epoch, so a
  // stale outcome compares unequal even when the agent id matches again.
  const composerTargetRef = useRef<string | null>(null)
  const composerEpochRef = useRef(0)

  // Reset composer state when the popover target changes
  useEffect(() => {
    composerTargetRef.current = threadView?.agent.id ?? null
    composerEpochRef.current += 1
    setDraft(''); setSendState('idle'); setSendFailReason(''); setApprovalState('idle'); setApprovalError(null); setFailedApprovalKey(null)
  }, [threadView?.agent.id])

  // Draggable popover: dragPos overrides the anchored position once the user
  // grabs the header. Resets when the popover retargets.
  const [dragPos, setDragPos] = useState<{ x: number; y: number } | null>(null)
  useEffect(() => { setDragPos(null) }, [threadView?.agent.id])

  const onHeaderPointerDown = useCallback((e: React.PointerEvent<HTMLDivElement>) => {
    if (!threadView) return
    // Buttons in the header keep their click behavior
    if (e.target instanceof Element && e.target.closest('button')) return
    e.preventDefault()
    const startX = e.clientX, startY = e.clientY
    const base = dragPos ?? { x: threadView.x, y: threadView.y }
    const parent = popoverRef.current?.offsetParent as HTMLElement | null
    const bounds = parent ? { w: parent.clientWidth, h: parent.clientHeight } : null
    const onMove = (ev: PointerEvent) => {
      let nx = base.x + (ev.clientX - startX)
      let ny = base.y + (ev.clientY - startY)
      if (bounds) {
        nx = Math.min(Math.max(nx, -180), bounds.w - 90)
        ny = Math.min(Math.max(ny, 0), bounds.h - 40)
      }
      setDragPos({ x: nx, y: ny })
    }
    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
  }, [threadView, dragPos])

  const sendToAgent = useCallback(async (agent: SceneAgent, text: string) => {
    const msg = text.trim()
    if (!msg) return
    const slotKey = agent.id.replace(/^slot-/, '')
    setSendState('sending')
    // The composer THIS send belongs to: the target agent AND the epoch of
    // its current open. The id alone cannot tell "still the same composer"
    // from "closed and reopened on the same agent" — the reopen reset a fresh
    // draft that a stale outcome must not erase or splice into.
    const epochAtSend = composerEpochRef.current
    const sameComposer = () =>
      composerTargetRef.current === agent.id && composerEpochRef.current === epochAtSend
    // Clear the sent payload NOW, not on acceptance: everything typed after
    // this instant is NEWER work that neither outcome may erase. The success
    // path deliberately does not touch the draft, and the failure path
    // APPENDS the payload back into whatever is here by then.
    setDraft('')
    // A send the server refused has to say so on the composer it was typed
    // into, and hand the payload back (#4198). Guarded on the SAME composer
    // (target + epoch): a late failure must not flag a retargeted or reopened
    // composer, or splice the old payload into its draft. The draft was
    // cleared at send start, so anything in it now was typed mid-flight and
    // is newer work: the restore APPENDS with whole-occurrence de-duplication
    // rather than replacing — clobbering newer text to recover older is the
    // regression class PR #4180 hit.
    const reportFailedSend = (reason?: string, opts?: { unconfirmed?: boolean }) => {
      if (!sameComposer()) return
      setSendState('failed')
      setSendFailReason(reason || '')
      setSendUnconfirmed(!!opts?.unconfirmed)
      setDraft(prev => {
        const keep = prev.replace(/\s+$/, '')
        if (!keep.trim()) return msg
        // EQUALITY only. The draft was cleared at send start, so anything
        // here now is NEW text typed while the send was in flight — it can
        // only equal the payload if the user deliberately retyped it, and
        // any containment heuristic beyond that guesses about intent: it
        // misread "do not deploy yet" as containing a retryable "deploy"
        // (review finding on #4198). When in doubt, APPEND — a duplicated
        // payload is visible and user-repairable, a dropped one is silent
        // and unrecoverable.
        if (keep === msg) return prev
        // Single-line <input>: a newline separator would be silently stripped
        // by the DOM, so the payload is appended after one space instead.
        return [keep, msg].join(' ')
      })
    }
    // One transport call for both branches. Mid-turn the message is a STEER --
    // "act on this now", injected into the running turn (the backend queues it
    // if steer is unavailable) -- and idle it starts or continues the turn;
    // `steer` is a flag of the same endpoint, not a different receipt shape.
    // The chat-core transport owns the receipt contract (`?ws=1` JSON receipt,
    // HTTP 4xx/5xx RESOLVE rather than reject, deadline) and never rejects, so
    // every outcome is branched on below. Without a receipt read every refused
    // send fell through to 'sent' -- the state asserting the opposite of what
    // happened, for precisely the errors that matter.
    const src = sourceFor(agent)
    const receipt = await sendTurn({ message: msg, slot: slotKey, steer: !!src?.running })
    switch (receipt.status) {
      case 'refused':
        // The server said no; nothing was sent, so the payload is safe to hand back.
        reportFailedSend(receipt.reason)
        return
      case 'transport-error':
        // The request never left (offline, DNS): restore-and-report is safe.
        reportFailedSend()
        return
      case 'unknown':
        // A 2xx whose body would not parse: the request was ACCEPTED and only
        // its answer is mangled, so this send may well be running. It gets
        // neither verdict: 'failed' would hand the payload back and invite a
        // retry that duplicates a delivered turn, and the 'sent' tick plus the
        // mini-thread echo below would assert a delivery nothing proves. The
        // composer drops back to idle with whatever newer text it holds, the
        // same silence the other send paths keep for this state.
        if (sameComposer()) setSendState('idle')
        return
      case 'response-late':
        // The deadline fired before ANY receipt: unlike `unknown`, nothing
        // proves the gateway ever saw the request. The draft was cleared at send
        // start, so silence here would discard the user's text with no evidence
        // of delivery. Hand it back with the core's delivery-unconfirmed copy
        // (check the transcript before sending again) -- a visible duplicate is
        // user-repairable, a dropped message is not. Same policy as ChatPage.
        reportFailedSend(i18nT('pages.chatPage.delivery_unconfirmed') as string, { unconfirmed: true })
        return
      case 'dispatched':
      case 'queued':
        break
    }
    lastSentRef.current = { slotKey, content: msg, at: Date.now() }
    // Composer state belongs to the composer open NOW: after a mid-flight
    // retarget — or a close-and-reopen of the same agent — the state is a
    // NEW composer's, and an older send may not acknowledge into it. The
    // draft is NOT cleared here: it was cleared at send start, so whatever
    // it holds now was typed while this send was in flight and is newer
    // work an acceptance must not erase.
    if (sameComposer()) {
      setSendState('sent')
      // Reset only if the tick still shows: a later send (same agent or a
      // retargeted popover) has moved the state to 'sending'/'failed' by the
      // time this fires, and an unconditional reset would re-enable submit
      // while that request is still in flight (review finding on #4198).
      setTimeout(() => setSendState(s => (s === 'sent' ? 'idle' : s)), 1500)
    }
    // Optimistically append to the mini thread — only on acceptance: an
    // echo of a message the server refused would assert it was delivered.
    setThreadView(tv => tv && tv.agent.id === agent.id
      ? { ...tv, messages: [...tv.messages, { role: 'user', content: msg }].slice(-THREAD_VIEW_MESSAGES) }
      : tv)
  }, [])

  const resolvePendingApproval = useCallback(async (agent: SceneAgent, action: 'approve' | 'reject') => {
    const src = sourceFor(agent)
    if (!src?.pendingApproval) return
    setApprovalState('resolving')
    setApprovalError(null)
    try {
      // The owner-bound target the slot sent with the approval: a bare id
      // recurs and could decide a later request under it. None was sent, so
      // the request cannot be named and the press fails like a stale one.
      const target = src.pendingApproval.target
      if (!target) throw noPendingApprovalError()
      await api.decideApproval(target, action)
      setApprovalState('idle')
    } catch (err) {
      const key = approvalGoneKey(src.pendingApproval.requestId, src.pendingApproval.target)
      setApprovalError(err)
      setApprovalState('failed')
      setFailedApprovalKey(key)
      if (isTerminalApprovalRefusal(err)) setGoneApprovalKey(key)
    }
  }, [])

  const tooltipSource = tooltip ? sourceFor(tooltip.agent) : undefined

  // In-world "New session" sign — creates a chat slot; the new agent enters
  // the scene through the live slot state. Rendered only when sources are wired.
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState('')
  const createSession = useCallback(async () => {
    setCreating(true)
    setCreateError('')
    try {
      // The person's own New session: it starts on their stored approval mode.
      await api.createChatSlot(undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, undefined, true)
    } catch (err) {
      // The button re-enables and no agent joins, so the refusal is said here.
      setCreateError(errMessage(err) || i18nT('pages.chatPage.unknown_error'))
    }
    setCreating(false)
  }, [])
  // Mirrors MAX_AGENTS in useAgentSync (kept local so tests can mock that module)
  const WORLD_CAPACITY = 8
  const worldFull = (sourcesRef.current?.length ?? 0) >= WORLD_CAPACITY
  const spawnEl = sources ? (
    <button
      onClick={createSession}
      disabled={creating || worldFull}
      title={worldFull ? i18nT('hooks.useSceneInteraction.all_slots_are_occupied') : i18nT('hooks.useSceneInteraction.create_a_new_chat_session_a_new_agent_joins_this')}
      style={{
        position: 'absolute', right: 10, bottom: 10, zIndex: 8,
        background: 'rgba(10,10,20,0.72)', border: '1.5px solid var(--accent, #f90)',
        borderRadius: 6, color: 'var(--accent, #f90)', fontSize: 11, fontWeight: 'bold',
        padding: '4px 10px', cursor: worldFull ? 'default' : 'pointer',
        opacity: creating || worldFull ? 0.45 : 0.9,
        fontFamily: 'var(--font-body, inherit)',
      }}
    >
      {creating ? i18nT('hooks.useSceneInteraction.summoning') : i18nT('hooks.useSceneInteraction.new_session')}
    </button>
  ) : null
  // The agent hand-off opens a chat, which would discard an unsent draft in the
  // open thread popover's composer, so it is offered only while no popover is open.
  const spawnErrorEl = sources && createError ? (
    <div style={{ position: 'absolute', right: 10, bottom: 40, zIndex: 8, maxWidth: 280, background: 'rgba(10,10,20,0.85)', borderRadius: 6 }}>
      <ErrorNotice
        variant="inline"
        message={createError}
        onDismiss={() => setCreateError('')}
        askAgent={!threadView}
        className="px-2 py-1.5 !text-[#f88]"
        testId="scene-create-error"
      />
    </div>
  ) : null

  const tooltipEl = tooltip && !threadView ? (
    <div style={{ position: 'absolute', left: tooltip.x, top: tooltip.y, background: '#111', border: '1px solid #555', borderRadius: 4, padding: '4px 8px', fontSize: 11, color: '#ccc', pointerEvents: 'none', whiteSpace: 'nowrap', zIndex: 10, maxWidth: 300 }}>
      <div style={{ color: '#f90', fontWeight: 'bold', overflow: 'hidden', textOverflow: 'ellipsis' }}>{tooltip.agent.name}</div>
      <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}><Circle size={8} fill={tooltip.agent.running ? '#4f4' : '#ccc'} color={tooltip.agent.running ? '#4f4' : '#ccc'} aria-hidden /> {agentStatusLine(tooltip.agent)}</div>
      {tooltipSource?.pendingApproval ? (
        <div style={{ color: '#fb0', display: 'flex', alignItems: 'center', gap: 4 }}><Pause size={10} aria-hidden /> {i18nT('hooks.useSceneInteraction.needs_approval')} {tooltipSource.pendingApproval.tool}</div>
      ) : null}
      {tooltipSource?.lastMessage ? (
        <div style={{ color: '#aab', overflow: 'hidden', textOverflow: 'ellipsis', display: 'flex', alignItems: 'center', gap: 4 }}><MessageSquare size={10} style={{ flexShrink: 0 }} aria-hidden /> <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{messagePreview(tooltipSource.lastMessage)}</span></div>
      ) : null}
      <div style={{ color: '#777', fontStyle: 'italic' }}>{tooltip.agent.running ? theme.active : theme.idle}</div>
      {extraLine && extraLine(tooltip.agent)}
      {tooltip.agent.kind === 'slot' ? (
        <div style={{ color: '#666', marginTop: 2 }}>{i18nT('hooks.useSceneInteraction.click_for_thread')}</div>
      ) : null}
    </div>
  ) : null

  const threadViewEl = threadView ? (
    <div
      ref={popoverRef}
      role="dialog"
      aria-label={i18nT('hooks.useSceneInteraction.recent_messages_for', { name: threadView.agent.name })}
      style={{ position: 'absolute', left: (dragPos ?? threadView).x, top: (dragPos ?? threadView).y, width: 272, background: '#15151f', border: '1px solid #555', borderRadius: 6, fontSize: 11, color: '#ccc', zIndex: 20, boxShadow: '0 4px 16px rgba(0,0,0,0.5)', overflow: 'hidden' }}
    >
      <div
        onPointerDown={onHeaderPointerDown}
        style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '6px 8px', borderBottom: '1px solid #333', cursor: 'grab', touchAction: 'none', userSelect: 'none' }}
      >
        <MiniGhost color={threadView.agent.color || '#e8ecf4'} />
        <span style={{ color: '#f90', fontWeight: 'bold', flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{threadView.agent.name}</span>
        <button
          onClick={() => openChat(threadView.agent)}
          style={{ background: '#2a2a3a', border: '1px solid #555', borderRadius: 4, color: '#ddd', fontSize: 10, padding: '2px 8px', cursor: 'pointer' }}
        >
          {i18nT('hooks.useSceneInteraction.open_chat')}
        </button>
        <button
          onClick={() => setThreadView(null)}
          aria-label={i18nT('hooks.useSceneInteraction.close_thread_view')}
          style={{ background: 'transparent', border: 'none', color: '#888', fontSize: 12, cursor: 'pointer', padding: '0 2px', lineHeight: 1 }}
        >
          <X size={12} aria-hidden />
        </button>
      </div>
      <div style={{ maxHeight: 180, overflowY: 'auto', padding: '6px 8px', display: 'flex', flexDirection: 'column', gap: 5 }}>
        {threadView.loading ? (
          <div style={{ color: '#777', fontStyle: 'italic' }}>{i18nT('hooks.useSceneInteraction.loading_thread')}</div>
        ) : threadView.error ? (
          <div style={{ color: '#c66' }}>{i18nT('hooks.useSceneInteraction.couldn_t_load_messages')}</div>
        ) : threadView.messages.length === 0 ? (
          <div style={{ color: '#777', fontStyle: 'italic' }}>{i18nT('hooks.useSceneInteraction.no_messages_yet')}</div>
        ) : (
          threadView.messages.map((m, i) => (
            <div key={i} style={{ display: 'flex', gap: 5, alignItems: 'baseline' }}>
              <span style={{ color: m.role === 'user' ? '#f90' : '#7a8', flexShrink: 0, fontWeight: 'bold' }}>
                {m.role === 'user' ? 'you' : 'kiro'}
              </span>
              <span style={{ color: '#bbb', overflow: 'hidden', display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical' }}>
                {messagePreview(m.content, 200)}
              </span>
            </div>
          ))
        )}
        {sourceFor(threadView.agent)?.running ? (
          <div style={{ color: '#7a8', fontStyle: 'italic' }}>{i18nT('hooks.useSceneInteraction.kiro_is_working')}</div>
        ) : null}
        <div ref={messagesEndRef} />
      </div>
      {(() => {
        const src = sourceFor(threadView.agent)
        const gone = !!src?.pendingApproval
          && goneApprovalKey === approvalGoneKey(src.pendingApproval.requestId, src.pendingApproval.target)
        return src?.pendingApproval && !gone ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '6px 8px', borderTop: '1px solid #333', background: '#241d10' }}>
            <span style={{ color: '#fb0', flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', display: 'flex', alignItems: 'center', gap: 4 }}>
              <Pause size={10} style={{ flexShrink: 0 }} aria-hidden /> {i18nT('hooks.useSceneInteraction.waiting_on_approval')} {src.pendingApproval.tool}
            </span>
            {/* This strip names the tool only, so a first-use AWS card is approved on the chat's own card. */}
            {!src.pendingApproval.rejectOnly && <button
              onClick={() => resolvePendingApproval(threadView.agent, 'approve')}
              disabled={approvalState === 'resolving'}
              style={{ background: '#1e4620', border: '1px solid #3a7a3d', borderRadius: 4, color: '#8f8', fontSize: 10, padding: '2px 8px', cursor: 'pointer' }}
            >
              {i18nT('hooks.useSceneInteraction.approve')}
            </button>}
            <button
              onClick={() => resolvePendingApproval(threadView.agent, 'reject')}
              disabled={approvalState === 'resolving'}
              style={{ background: '#46201e', border: '1px solid #7a3d3a', borderRadius: 4, color: '#f88', fontSize: 10, padding: '2px 8px', cursor: 'pointer' }}
            >
              {i18nT('hooks.useSceneInteraction.deny')}
            </button>
          </div>
        ) : null
      })()}
      {(() => {
        const pending = sourceFor(threadView.agent)?.pendingApproval
        if (approvalState !== 'failed' || !failedApprovalKey) return false
        // A click that lost the race keeps its notice after the winner's frame
        // clears the pending approval: it is this popover's only word that the
        // click lost. It still never sits over a later request.
        if (!pending) return !!alreadyResolvedDecision(approvalError)
        return failedApprovalKey === approvalGoneKey(pending.requestId, pending.target)
      })() ? (
        isTerminalApprovalRefusal(approvalError) ? (
          // A gone approval is status, not a failure: nothing the user did failed.
          <div role="status" data-testid="scene-approval-gone" style={{ padding: '6px 8px', borderTop: '1px solid #333', color: '#aaa' }}>{approvalFailureText(approvalError)}</div>
        ) : (
          // No hand-off: the composer below may hold an unsent draft, and the
          // hand-off navigates to the chat, which would discard it. The red is
          // the theme's danger token, not a fixed hex.
          <ErrorNotice
            variant="inline"
            testId="scene-approval-failure"
            report={reportForError(approvalError)}
            message={approvalFailureText(approvalError)}
            className="px-2 pb-1.5 !text-[var(--danger)]"
          />
        )
      ) : null}
      <div style={{ display: 'flex', gap: 6, padding: '6px 8px', borderTop: '1px solid #333' }}>
        <input
          value={draft}
          onChange={e => setDraft(e.target.value)}
          {...ime.bindComposition()}
          onKeyDown={e => {
            if (e.key !== 'Enter' || e.shiftKey) return
            if (ime.claimEnter(e)) sendToAgent(threadView.agent, draft)
          }}
          placeholder={sourceFor(threadView.agent)?.running ? i18nT('hooks.useSceneInteraction.steer_this_agent') : i18nT('hooks.useSceneInteraction.message_this_agent')}
          aria-label={i18nT('hooks.useSceneInteraction.message', { name: threadView.agent.name })}
          style={{ flex: 1, background: '#0d0d15', border: '1px solid #444', borderRadius: 4, color: '#ddd', fontSize: 11, padding: '4px 7px', outline: 'none' }}
        />
        {/* The red Retry treatment is for a send that FAILED. An unconfirmed one
            keeps the neutral Send button: the warn line below says to check the
            transcript first, and a red "Retry" would invite the duplicate it
            warns against. */}
        <button
          onClick={() => sendToAgent(threadView.agent, draft)}
          disabled={sendState === 'sending' || !draft.trim()}
          aria-label={sendState === 'sending' ? i18nT('hooks.useSceneInteraction.sending_message') : sendState === 'sent' ? i18nT('hooks.useSceneInteraction.message_sent') : sendFailedHard ? i18nT('hooks.useSceneInteraction.retry_sending_message') : i18nT('hooks.useSceneInteraction.send_message')}
          style={{ background: '#2a2a3a', border: '1px solid #555', borderRadius: 4, color: sendFailedHard ? '#f88' : '#ddd', fontSize: 10, padding: '2px 9px', cursor: 'pointer', opacity: draft.trim() ? 1 : 0.5 }}
        >
          {sendState === 'sending' ? '…' : sendState === 'sent' ? <Check size={12} aria-hidden /> : sendFailedHard ? i18nT('hooks.useSceneInteraction.retry') : i18nT('hooks.useSceneInteraction.send')}
        </button>
      </div>
      {/* Visible to everyone, not hover-only: a tooltip on the Retry button is
          unreachable for keyboard, touch, and AT users (UX review on #4198).
          Framed by the same core-owned entry the feature-request path uses — no
          new string. */}
      {/* No hand-off: the composer above holds the unsent draft this failure
          handed back — navigating to the chat would discard it. */}
      {sendFailedHard && sendFailReason ? (
        <ErrorNotice
          variant="inline"
          message={i18nT('pages.chatPage.send_failed_with_error', { error: sendFailReason }) as string}
          // The popover is fixed dark chrome in every theme, so the theme's
          // `text-danger` (dark red on light themes) is not legible here; the
          // popover's own dark-safe red wins over the component's token.
          className="px-2 pb-1.5 !text-[#f88]"
        />
      ) : null}
      {/* An UNCONFIRMED delivery is a warning, not an error (nothing failed for
          certain), so it is not dressed as one: a warn-tone status line with a
          warn glyph, never ErrorNotice's red. Explicit dark-safe colour: the
          popover chrome is dark in every theme (see the ErrorNotice above). */}
      {sendState === 'failed' && sendFailReason && sendUnconfirmed ? (
        <div role="status" className="flex items-start gap-1.5 px-2 pb-1.5 text-[12px]" style={{ color: '#fb0' }}>
          <AlertTriangle size={14} className="shrink-0 mt-px" aria-hidden="true" />
          <span style={{ overflowWrap: 'anywhere' }}>{sendFailReason}</span>
        </div>
      ) : null}
    </div>
  ) : null

  return {
    canvasProps: { onMouseMove, onMouseLeave, onClick, style: { cursor: tooltip?.agent.kind === 'slot' ? 'pointer' : 'default' } },
    tooltipEl: (
      <>
        {tooltipEl}
        {threadViewEl}
        {spawnEl}
        {spawnErrorEl}
      </>
    ),
  }
}
